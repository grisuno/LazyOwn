"""Blindspot review contract for the lazy autonomous loop.

Mined from sapper-v2's blindspot dispatch and reimplemented LazyOwn-native:
one LLM pass over the task graph that asks what the campaign is
overlooking — unvalidated assumptions, knowledge gaps, untested risks —
and turns every finding into a hint the planner already consumes.

One contract per file (SOLID): this module owns blindspot parsing,
prompt fencing and review application. LLM access and hint storage are
injected, so ``modules.lazy_loop`` stays the only orchestrator and no
import cycle appears.

State model:
    graph content -> UNTRUSTED data fenced in the prompt
    review result -> hints (``[blindspot/<risk>] area: question``)

Blindspot reviews never mutate goals or intents: they only add hints,
the same lever an operator uses with ``lazy_hint``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from modules.loop import prompt_doc as _prompt_doc

BLINDSPOT_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
BLINDSPOT_RISKS = ("high", "medium", "low")
BLINDSPOT_MAX_FINDINGS = 7
BLINDSPOT_PROMPT_LIMIT = 4000

BLINDSPOT_PROMPT = _prompt_doc.body("blindspot_review")


@dataclass(frozen=True)
class BlindspotFinding:
    """One identified blindspot.

    Attributes:
        area: Short label of the overlooked area.
        risk: ``high``, ``medium`` or ``low``.
        question: The specific question the campaign should answer.
        suggestion: How to resolve the blindspot, may be empty.
    """

    area: str
    risk: str
    question: str
    suggestion: str = ""

    def as_hint(self) -> str:
        """Render the finding as a hint line the planner consumes.

        Returns:
            ``[blindspot/<risk>] <area>: <question> - suggestion``.
        """
        text = f"[blindspot/{self.risk}] {self.area}: {self.question}"
        if self.suggestion:
            text += f" - suggestion: {self.suggestion}"
        return text


def parse_blindspots(raw: str) -> list[BlindspotFinding]:
    """Parse blindspot findings from a model reply.

    Accepts a fenced or bare JSON object with ``data.blindspots`` (or a
    bare list). Invalid entries are dropped instead of failing the whole
    review; ``accepted: false`` yields no findings.

    Args:
        raw: Raw model output.

    Returns:
        Findings capped at ``BLINDSPOT_MAX_FINDINGS``, area/question
        trimmed, risk normalized (unknown values become ``medium``).
    """
    text = str(raw or "").strip()
    match = BLINDSPOT_FENCE_RE.search(text)
    if match:
        text = match.group(1).strip()
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    if data.get("accepted") is False:
        return []
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    spots = payload.get("blindspots") if isinstance(payload, dict) else None
    if not isinstance(spots, list):
        return []
    out: list[BlindspotFinding] = []
    for spot in spots[: BLINDSPOT_MAX_FINDINGS * 2]:
        if not isinstance(spot, dict):
            continue
        question = str(spot.get("question", "")).strip()
        if not question:
            continue
        area = str(spot.get("area", "unknown")).strip() or "unknown"
        risk = str(spot.get("risk", "medium")).strip().lower()
        if risk not in BLINDSPOT_RISKS:
            risk = "medium"
        suggestion = str(spot.get("suggestion", "")).strip()
        out.append(BlindspotFinding(area=area[:120], risk=risk, question=question[:400], suggestion=suggestion[:400]))
        if len(out) >= BLINDSPOT_MAX_FINDINGS:
            break
    return out


def _fence(text: str, limit: int) -> str:
    """Return one fenced block that no content can terminate early.

    Args:
        text: Untrusted block content.
        limit: Maximum characters kept from the content.

    Returns:
        The content inside a fenced block; backticks are replaced so a
        hostile block can never emit a closing fence of its own.
    """
    body = str(text or "")[:limit].replace("`", "'")
    return f"```\n{body}\n```"


def build_blindspot_prompt(goal: str, context: str) -> str:
    """Render the blindspot prompt with fenced untrusted content.

    Args:
        goal: Task goal text, truncated to the prompt limit.
        context: Bounded graph/activity context, truncated to the limit.

    Returns:
        Prompt text with both blocks fenced so model JSON or target
        content cannot terminate the data block early.
    """
    values = {
        "Goal": _fence(goal, BLINDSPOT_PROMPT_LIMIT),
        "Context": _fence(context, BLINDSPOT_PROMPT_LIMIT),
    }
    try:
        from modules.loop import loop_prompts

        rendered = loop_prompts.effective("blindspot_review", values)
        if rendered:
            return rendered
    except Exception:
        pass
    return BLINDSPOT_PROMPT.replace("{{Goal}}", values["Goal"]).replace("{{Context}}", values["Context"])


class BlindspotReview:
    """Run one blindspot review and apply findings as hints.

    The review is a single LLM call over the task context; findings
    become hints through the injected ``add_hint`` callable so the loop
    keeps its single hint-writing path.

    Args:
        complete: Callable ``(prompt, max_tokens) -> reply text``.
        add_hint: Callable ``(hint_text) -> hint node or None``.
    """

    def __init__(self, complete, add_hint) -> None:
        """Bind the LLM callable and the hint sink."""
        self._complete = complete
        self._add_hint = add_hint

    def run(self, goal: str, context: str) -> list[BlindspotFinding]:
        """Review the task and write one hint per finding.

        Args:
            goal: Task goal text.
            context: Bounded graph and activity context.

        Returns:
            The applied findings; empty when the reviewer is unavailable,
            the reply does not parse or nothing is missing.
        """
        findings = self._review(goal, context)
        return self.apply(findings)

    def _review(self, goal: str, context: str) -> list[BlindspotFinding]:
        """Call the model once and parse the reply."""
        if self._complete is None:
            return []
        try:
            reply = self._complete(build_blindspot_prompt(goal, context), 600) or ""
        except Exception:
            return []
        return parse_blindspots(reply)

    def apply(self, findings: list[BlindspotFinding]) -> list[BlindspotFinding]:
        """Write hints for the findings already parsed.

        A hint counts as applied when the sink accepts the write without
        raising; the sink's return value is irrelevant so any storage
        callable (a list append, an engine method) works.

        Args:
            findings: Findings to surface; capped at the module limit.

        Returns:
            The findings whose hint write succeeded.
        """
        applied: list[BlindspotFinding] = []
        for finding in findings[:BLINDSPOT_MAX_FINDINGS]:
            if self._add_hint is None:
                break
            try:
                self._add_hint(finding.as_hint())
                applied.append(finding)
            except Exception:
                continue
        return applied


__all__ = [
    "BlindspotFinding",
    "BlindspotReview",
    "BLINDSPOT_MAX_FINDINGS",
    "BLINDSPOT_PROMPT",
    "build_blindspot_prompt",
    "parse_blindspots",
]
