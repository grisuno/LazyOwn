"""Intercept rules: first-match priority, strict judge verdicts, fail closed.

A command is decided by the highest-priority matching rule. When no rule
matches, an optional judge may allow, ask, or deny; a malformed, empty, or
unavailable judge answer falls back to the configured fail action (deny by
default). A request that becomes pending has no default approval.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass

VERDICTS = ("allow", "ask", "deny")
RULE_KINDS = ("regex", "argv_prefix")
MAX_ARGV_PREFIX = 8
_SHELL_META = re.compile(r"[;&|<>$`(){}\[\]\n\r]")

_DENYLIST_GROUPS = (
    "sh bash zsh dash ksh fish csh tcsh ash mksh rbash pwsh powershell python pypy ipython perl ruby irb "
    "node deno bun php lua luajit rscript tclsh wish expect awk gawk mawk nawk sed jshell osascript",
    "env command builtin exec eval source . nohup timeout nice ionice stdbuf setsid chroot unshare nsenter "
    "systemd-run su sudo doas pkexec runuser setpriv sg watch busybox toybox xargs parallel make gmake "
    "mapfile trap script find ssh scp sftp rsync socat ncat nc netcat flock strace ltrace gdb "
    "taskset chrt unbuffer rlwrap firejail bwrap proot proxychains torsocks tar zip vim vi nvim emacs less more man tmux",
    "npm npx pnpm yarn bunx corepack pip pipx uv uvx poetry conda composer gem bundle bundler rake cargo go "
    "mvn gradle dotnet apt apt-get dpkg dnf yum rpm pacman apk brew snap flatpak",
    "git cmake ctest cpack",
    "sqlmap sqlmapapi sqlite nmap ffuf",
    "docker docker-compose podman nerdctl kubectl helm ansible ansible-playbook terraform pulumi vagrant",
    "rm dd mkfs mkswap wipefs fdisk sfdisk parted shred truncate chmod chown kill pkill killall systemctl service "
    "iptables ip6tables nft ufw mount umount swapoff shutdown reboot poweroff halt init telinit crontab "
    "insmod rmmod modprobe",
)
ALWAYS_ALLOW_DENYLIST = frozenset(name for group in _DENYLIST_GROUPS for name in group.split())
_LAUNCHER_EXTENSIONS = (".exe", ".cmd", ".bat", ".ps1", ".py", ".pl", ".rb", ".sh", ".bash", ".lua", ".php", ".js")


@dataclass(frozen=True)
class Rule:
    """One ordered intercept rule.

    Attributes:
        pattern: Regular expression, or a JSON argv array for ``argv_prefix``.
        verdict: ``allow``, ``ask`` or ``deny``.
        priority: Higher wins; ties keep insertion order.
        reason: Operator-facing explanation.
        kind: ``regex`` or ``argv_prefix``.
    """

    pattern: str
    verdict: str
    priority: int = 0
    reason: str = ""
    kind: str = "regex"

    def compile_error(self) -> str:
        """Return the rule validation error, or ``""`` when it is valid.

        Returns:
            Empty string for a valid rule, otherwise the parser error.
        """
        if self.kind == "argv_prefix":
            argv = argv_prefix(self.pattern)
            if argv is None:
                return "argv_prefix must be a JSON array of 1-8 non-empty strings"
            return ""
        if self.kind != "regex":
            return f"unknown rule kind {self.kind!r}"
        try:
            re.compile(self.pattern)
        except re.error as exc:
            return str(exc)
        return ""

    def matches(self, command: str) -> bool:
        """Return whether the rule matches a command.

        Args:
            command: Command line.

        Returns:
            True on a regex match or an exact argv-prefix match; an invalid
            rule never matches.
        """
        if self.kind == "argv_prefix":
            return argv_prefix_matches(command, self.pattern)
        try:
            return re.search(self.pattern, command or "", re.IGNORECASE) is not None
        except re.error:
            return False


def argv_prefix(pattern: str) -> list[str] | None:
    """Parse an argv-prefix pattern.

    Args:
        pattern: JSON array text such as ``["git","push"]``.

    Returns:
        The validated token list, or ``None`` when malformed.
    """
    try:
        data = json.loads(pattern) if isinstance(pattern, str) else pattern
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_ARGV_PREFIX:
        return None
    tokens = [str(item) for item in data]
    if any(not token or "\x00" in token for token in tokens):
        return None
    return tokens


def program_name(token: str) -> str:
    """Normalise a program token for the always-allow denylist.

    Applies basename, lower case, ``mkfs.*`` folding, launcher/script
    extension removal and trailing version stripping so ``/usr/bin/Python3.11``,
    ``sqlmap.py`` and ``nmap.exe`` all resolve to their bare names.

    Args:
        token: First argv token of a command.

    Returns:
        The normalised program name.
    """
    name = str(token or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.startswith("mkfs."):
        return "mkfs"
    for extension in _LAUNCHER_EXTENSIONS:
        if name.endswith(extension):
            name = name[: -len(extension)]
            break
    end = len(name)
    while end and (name[end - 1] == "." or name[end - 1].isdigit()):
        end -= 1
    return name[:end] if 0 < end < len(name) else name


def argv_allow_denied(program: str) -> bool:
    """Return whether an argv allow rule may never name this program.

    Args:
        program: First argv token.

    Returns:
        True when the program can run arbitrary code or cause unbounded
        damage whatever its arguments.
    """
    return program_name(program) in ALWAYS_ALLOW_DENYLIST


def check_argv_allow(tokens: list[str] | None) -> str:
    """Return the refusal for an always-allow of these tokens, or ``""``.

    Args:
        tokens: Argv prefix an allow rule would use.

    Returns:
        A model-facing refusal, empty when the prefix is acceptable.
    """
    if tokens and argv_allow_denied(str(tokens[0])):
        return (
            f"program {str(tokens[0])!r} cannot be always allowed: it can run arbitrary code "
            "or cause unbounded damage whatever its arguments"
        )
    return ""


def simple_argv(command: str) -> list[str] | None:
    """Return the argv of one simple command, or ``None`` when it is compound.

    A pipeline, list, redirection, substitution, subshell or background job
    does not inherit an argv-prefix allow. Quotes are parsed with shlex.

    Args:
        command: Shell command line.

    Returns:
        The parsed argv, or ``None`` for compound input.
    """
    text = str(command or "").strip()
    if not text or _SHELL_META.search(text):
        return None
    try:
        argv = shlex.split(text)
    except ValueError:
        return None
    return argv or None


def argv_prefix_matches(command: str, pattern: str) -> bool:
    """Return whether a simple command starts with the exact argv prefix.

    Args:
        command: Shell command line.
        pattern: JSON argv array.

    Returns:
        True only when the command is simple and its leading tokens equal
        the pattern exactly.
    """
    expected = argv_prefix(pattern)
    if not expected:
        return False
    argv = simple_argv(command)
    if argv is None:
        return False
    return argv[: len(expected)] == expected


_SEGMENT_SPLIT = re.compile(r"[;&|\n]+")


def argv_prefix_may_match(command: str, pattern: str) -> bool:
    """Return whether a compound command may run the argv prefix.

    Every shell segment is parsed on its own, so ``echo x | git push``
    may run ``["git", "push"]`` even though the whole line is compound.

    Args:
        command: Shell command line.
        pattern: JSON argv array.

    Returns:
        True when any segment carries the prefix as a token run.
    """
    expected = argv_prefix(pattern)
    if not expected:
        return False
    if argv_prefix_matches(command, pattern):
        return True
    for segment in _SEGMENT_SPLIT.split(str(command or "")):
        text = segment.strip()
        if not text:
            continue
        try:
            argv = shlex.split(text)
        except ValueError:
            continue
        for start in range(len(argv)):
            if argv[start : start + len(expected)] == expected:
                return True
    return False


def human_only(rules: list[Rule], command: str) -> bool:
    """Return whether a winning ask must stay with an operator.

    An ask that outranks a deny rule which matches, or may match, the
    command is never answered by turbo: the deny stays a human call.

    Args:
        rules: Candidate rules.
        command: Command line.

    Returns:
        True only when the winning rule is an ask shadowing a deny.
    """
    ordered = sorted(enumerate(rules or []), key=lambda pair: (-int(pair[1].priority), pair[0]))
    winner_at = None
    for position, (_index, rule) in enumerate(ordered):
        if rule.matches(command):
            winner_at = position
            break
    if winner_at is None or ordered[winner_at][1].verdict != "ask":
        return False
    for _index, rule in ordered[winner_at + 1 :]:
        if rule.verdict != "deny":
            continue
        if rule.matches(command):
            return True
        if rule.kind == "argv_prefix" and argv_prefix_may_match(command, rule.pattern):
            return True
    return False


def first_match(rules: list[Rule], command: str) -> Rule | None:
    """Return the highest-priority matching rule.

    Args:
        rules: Candidate rules.
        command: Command line.

    Returns:
        The winning rule, or ``None``.
    """
    ordered = sorted(enumerate(rules or []), key=lambda pair: (-int(pair[1].priority), pair[0]))
    for _, rule in ordered:
        if rule.matches(command):
            return rule
    return None


def parse_verdict(raw: str) -> dict | None:
    """Parse a strict judge verdict.

    Accepts a JSON object with ``verdict`` and ``comment`` or a single line
    ``allow|ask|deny: comment``. A verdict without a comment is invalid, so a
    refusal can never be silently converted into an approval.

    Args:
        raw: Raw judge output.

    Returns:
        ``{"verdict", "comment"}`` or ``None`` when the answer is unusable.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    body = text
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z0-9]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body).strip()
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        verdict = str(data.get("verdict") or data.get("decision") or "").strip().lower()
        comment = str(data.get("comment") or data.get("reason") or "").strip()
        if verdict in VERDICTS and comment:
            return {"verdict": verdict, "comment": comment[:500]}
        return None
    line = body.splitlines()[0].strip()
    match = re.match(r"^(allow|ask|deny)\b\s*[:\-]?\s*(.*)$", line, re.IGNORECASE)
    if not match:
        return None
    verdict = match.group(1).lower()
    comment = match.group(2).strip()
    if not comment:
        return None
    return {"verdict": verdict, "comment": comment[:500]}


def decide(
    rules: list[Rule],
    command: str,
    judge_verdict: dict | None = None,
    fail_action: str = "deny",
) -> dict:
    """Decide one command with rules, then the judge, then fail policy.

    Args:
        rules: Ordered intercept rules.
        command: Command line.
        judge_verdict: Parsed judge answer, if any.
        fail_action: ``allow`` or ``deny`` when no usable verdict exists.

    Returns:
        ``{"verdict", "reason", "source"}``.
    """
    matched = first_match(rules, command)
    if matched is not None:
        return {"verdict": matched.verdict, "reason": matched.reason, "source": "rule"}
    if isinstance(judge_verdict, dict):
        verdict = str(judge_verdict.get("verdict", "")).strip().lower()
        if verdict in VERDICTS:
            return {
                "verdict": verdict,
                "reason": str(judge_verdict.get("comment", ""))[:300],
                "source": "judge",
            }
    fallback = str(fail_action or "deny").strip().lower()
    if fallback not in ("allow", "deny"):
        fallback = "deny"
    return {"verdict": fallback, "reason": "no rule match and no usable judge verdict", "source": "fail_policy"}
