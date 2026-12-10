"""Local lessons distilled from loop traffic and ranked for prompts.

A lesson is a one-line local prior ("lockout observed, stop the spray"),
never ground truth; the prompt block says so explicitly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from modules.reference_corpus.config import reference_root
from modules.reference_corpus.ingestion import _read_jsonl_rows, iter_raw_lines

_LESSON_SITUATION_CHARS = 160
_LESSON_CONFIDENCE = 0.7
_LESSON_CONFIDENCE_WEIGHT = 0.1
_LESSON_PROMPT_CHARS = 220
_LESSON_TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")
DEFAULT_LESSON_LIMIT = 3


def lessons_from_traffic(task: str, sessions_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Derive generic lessons from one loop task's traffic trace.

    Args:
        task: Task id.
        sessions_dir: Sessions root override.

    Returns:
        Deduplicated lesson mappings with a stable id per
        ``(verb, failure_class)``.
    """
    from modules.chain_distill import locate_traces
    from modules.failure_verdict import FailureClass, classify_failure

    messages = {
        FailureClass.LOCKOUT: "Account lockout observed; stop the spray family and pivot.",
        FailureClass.PERMISSION: "Permission denied; prefer an alternate privilege path over retrying.",
        FailureClass.AUTH: "Authentication failed; validate credentials before reuse.",
        FailureClass.TOOL_MISSING: "Tool unavailable on host; prefer a native or present alternative.",
        FailureClass.TIMEOUT: "Step timed out; reduce scope or raise the verb timeout.",
        FailureClass.NETWORK: "Network failure; confirm reachability and port before retrying.",
    }
    _exp, traffic = locate_traces(task, sessions_dir)
    if traffic is None:
        return []
    seen: set[tuple[str, str]] = set()
    lessons: list[dict[str, Any]] = []
    for row in _read_jsonl_rows(Path(traffic)):
        command = str(row.get("command", "") or "")
        output = str(row.get("output", "") or "")
        if not command or not output:
            continue
        verdict = classify_failure(command, output)
        message = messages.get(verdict.failure_class)
        if message is None:
            continue
        verb = command.split()[0].lower()
        key = (verb, verdict.failure_class.value)
        if key in seen:
            continue
        seen.add(key)
        lessons.append(
            {
                "id": f"{task}:{verb}:{verdict.failure_class.value}",
                "phase": "",
                "tool_class": verb,
                "situation": command[:_LESSON_SITUATION_CHARS],
                "lesson": message,
                "evidence_ref": str(row.get("digest", "") or ""),
                "confidence": _LESSON_CONFIDENCE,
            }
        )
    return lessons


def append_lessons(root: Path, lessons: Iterable[Mapping[str, Any]]) -> int:
    """Append new lessons by id to ``derived/lessons.jsonl``.

    Args:
        root: Corpus root.
        lessons: Candidate lessons.

    Returns:
        Number of new rows written.
    """
    path = Path(root) / "derived" / "lessons.jsonl"
    existing = load_lessons(root)
    known = {str(row.get("id", "")) for row in existing}
    fresh: list[dict[str, Any]] = []
    for row in lessons:
        lesson_id = str(row.get("id", ""))
        if lesson_id in known:
            continue
        known.add(lesson_id)
        fresh.append(dict(row))
    if not fresh:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in fresh:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(fresh)


def load_lessons(root: Path | None = None) -> list[dict[str, Any]]:
    """Load local reference lessons from ``derived/lessons.jsonl``.

    Args:
        root: Corpus root; resolved when omitted.

    Returns:
        Parsed lesson mappings; malformed lines are skipped.
    """
    target = Path(root) if root is not None else reference_root()
    if not target:
        return []
    path = Path(target) / "derived" / "lessons.jsonl"
    lessons: list[dict[str, Any]] = []
    if not path.is_file():
        return lessons
    for line in iter_raw_lines(path):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            lessons.append(data)
    return lessons


def _lesson_tokens(text: str) -> set[str]:
    return {token for token in _LESSON_TOKEN_RE.findall(str(text).lower())}


def rank_lessons(
    intent: str, lessons: Sequence[Mapping[str, Any]], limit: int = DEFAULT_LESSON_LIMIT
) -> list[dict[str, Any]]:
    """Rank lessons by token overlap with an intent.

    Args:
        intent: Goal or intent text.
        lessons: Candidate lessons.
        limit: Maximum rows returned.

    Returns:
        Best lessons first, each with a ``score`` key.
    """
    wanted = _lesson_tokens(intent)
    if not wanted:
        return []
    scored: list[tuple[float, dict[str, Any]]] = []
    for lesson in lessons:
        haystack = " ".join(
            str(lesson.get(key, "") or "") for key in ("situation", "lesson", "tool_class", "phase")
        )
        candidate = _lesson_tokens(haystack)
        if not candidate:
            continue
        overlap = len(wanted & candidate)
        if not overlap:
            continue
        score = overlap / (len(wanted) ** 0.5 * len(candidate) ** 0.5)
        try:
            score += _LESSON_CONFIDENCE_WEIGHT * float(lesson.get("confidence", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass
        row = dict(lesson)
        row["score"] = round(score, 4)
        scored.append((score, row))
    scored.sort(key=lambda item: -item[0])
    return [row for _, row in scored[: max(1, int(limit))]]


def lessons_context(intent: str, limit: int = DEFAULT_LESSON_LIMIT, root: Path | None = None) -> str:
    """Render the best matching reference lessons as one prompt block.

    Args:
        intent: Goal or intent text.
        limit: Maximum lessons.
        root: Corpus root; resolved when omitted.

    Returns:
        Newline-joined lesson bullets, empty when nothing matches.
    """
    ranked = rank_lessons(intent, load_lessons(root), limit=limit)
    if not ranked:
        return ""
    lines = ["Reference lessons (local prior, not ground truth):"]
    for row in ranked:
        lines.append(f"- [{row.get('phase', '')}] {str(row.get('lesson', ''))[:_LESSON_PROMPT_CHARS]}")
    return "\n".join(lines)
