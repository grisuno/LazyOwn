"""Intercept rules: first-match priority, strict judge verdicts, fail closed.

A command is decided by the highest-priority matching rule. When no rule
matches, an optional judge may allow, ask, or deny; a malformed, empty, or
unavailable judge answer falls back to the configured fail action (deny by
default). A request that becomes pending has no default approval.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

VERDICTS = ("allow", "ask", "deny")


@dataclass(frozen=True)
class Rule:
    """One ordered intercept rule.

    Attributes:
        pattern: Regular expression matched against the command.
        verdict: ``allow``, ``ask`` or ``deny``.
        priority: Higher wins; ties keep insertion order.
        reason: Operator-facing explanation.
    """

    pattern: str
    verdict: str
    priority: int = 0
    reason: str = ""

    def compile_error(self) -> str:
        """Return the regex compilation error, or ``""`` when the rule is valid.

        Returns:
            Empty string for a valid pattern, otherwise the ``re.error`` text.
        """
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
            True on a regex match; an invalid regex never matches.
        """
        try:
            return re.search(self.pattern, command or "", re.IGNORECASE) is not None
        except re.error:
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
