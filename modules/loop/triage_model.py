"""Advisory duplicate-finding triage through a small decision model.

The deterministic signature check stays authoritative. This layer only adds
an advisory opinion for findings that look different textually but may share a
root cause. Every failure path returns "no opinion", and only a confident
"duplicate" answer changes the caller's outcome.
"""

from __future__ import annotations

import json
import re

DEFAULT_MIN_CONFIDENCE = 0.5
MAX_CANDIDATES = 15
MAX_FIELD = 300
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\n?(.*?)(?:```|\Z)", re.DOTALL)


def _settings() -> dict:
    """Return the resolved triage configuration."""
    try:
        from modules import orchestrator_config

        return orchestrator_config.loop_intel_config("triage_model")
    except Exception:
        return {"enabled": False, "min_confidence": DEFAULT_MIN_CONFIDENCE}


def threshold() -> float:
    """Return the configured confidence threshold in ``[0, 1]``."""
    try:
        value = float(_settings().get("min_confidence", DEFAULT_MIN_CONFIDENCE))
    except (TypeError, ValueError):
        value = DEFAULT_MIN_CONFIDENCE
    return min(1.0, max(0.0, value))


def _candidate(node) -> dict:
    """Project one finding node into a bounded triage candidate."""
    meta = getattr(node, "meta", {}) or {}
    return {
        "id": int(getattr(node, "node_id", 0) or 0),
        "summary": " ".join(str(getattr(node, "text", "")).split())[:MAX_FIELD],
        "severity": str(meta.get("severity", ""))[:40],
        "class": str(meta.get("outcome_class", ""))[:80],
    }


def build_prompt(candidate: dict, existing: list[dict]) -> str:
    """Build the closed-list duplicate question.

    Args:
        candidate: New finding projection.
        existing: Bounded existing finding projections.

    Returns:
        Prompt asking for one JSON verdict.
    """
    rows = "\n".join(
        f"- id={row['id']} severity={row['severity']} class={row['class']} summary={row['summary']}" for row in existing
    )
    if rows:
        try:
            from modules.loop.boundary import fence

            rows = fence("triage_existing", rows)
        except Exception:
            pass
    try:
        from modules.loop import loop_prompts

        return loop_prompts.effective(
            "finding_triage",
            {
                "Severity": candidate["severity"],
                "Class": candidate["class"],
                "Summary": candidate["summary"],
                "Existing": rows or "(none)",
            },
        )
    except Exception:
        return (
            "You triage authorized penetration-testing findings. Decide whether the NEW finding "
            "is the same root cause, endpoint and parameter as exactly one EXISTING finding.\n"
            'Answer only JSON: {"duplicate_id": <existing id or 0>, "confidence": <0..1>, "reason": "<short>"}.\n'
            "A different entry point, parameter or privilege level is NOT a duplicate. "
            "Use 0 when unsure.\n\n"
            f"NEW finding: severity={candidate['severity']} class={candidate['class']} summary={candidate['summary']}\n"
            f"EXISTING findings:\n{rows or '(none)'}"
        )


def _parse(reply: str, ids: set[int]) -> dict:
    """Parse one model verdict without raising.

    Args:
        reply: Raw completion.
        ids: Allowed existing ids.

    Returns:
        ``{"duplicate_id", "confidence", "reason"}``; zero id on any problem.
    """
    text = str(reply or "").strip()
    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    if start < 0:
        return {"duplicate_id": 0, "confidence": 0.0, "reason": "unparseable"}
    try:
        data = json.loads(text[start:])
    except ValueError:
        return {"duplicate_id": 0, "confidence": 0.0, "reason": "unparseable"}
    if not isinstance(data, dict):
        return {"duplicate_id": 0, "confidence": 0.0, "reason": "unparseable"}
    try:
        duplicate_id = int(data.get("duplicate_id", 0) or 0)
    except (TypeError, ValueError):
        duplicate_id = 0
    try:
        confidence = float(data.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    if duplicate_id not in ids:
        duplicate_id = 0
    return {
        "duplicate_id": duplicate_id,
        "confidence": min(1.0, max(0.0, confidence)),
        "reason": " ".join(str(data.get("reason", "")).split())[:200],
    }


def classify(candidate_node, existing_nodes, pool=None) -> dict:
    """Return an advisory duplicate verdict for one finding.

    Args:
        candidate_node: New finding node.
        existing_nodes: Existing finding nodes.
        pool: Optional ``LlmPool``-compatible object.

    Returns:
        ``{"duplicate", "node_id", "confidence", "reason", "advisory"}``.
        ``duplicate`` is only true when the answer is confident and names one
        existing finding.
    """
    return classify_text(
        str(getattr(candidate_node, "text", "")),
        existing_nodes,
        severity=str((getattr(candidate_node, "meta", {}) or {}).get("severity", "")),
        vulnclass=str((getattr(candidate_node, "meta", {}) or {}).get("vulnclass", "")),
        pool=pool,
    )


def classify_text(
    text: str,
    existing_nodes,
    severity: str = "",
    vulnclass: str = "",
    pool=None,
) -> dict:
    """Return an advisory duplicate verdict for a not-yet-created finding.

    Args:
        text: Finding summary.
        existing_nodes: Existing finding nodes.
        severity: Declared severity.
        vulnclass: Declared vulnerability class.
        pool: Optional ``LlmPool``-compatible object.

    Returns:
        The same mapping as :func:`classify`.
    """
    neutral = {"duplicate": False, "node_id": 0, "confidence": 0.0, "reason": "", "advisory": True}
    settings = _settings()
    if not settings.get("enabled", False):
        return neutral
    candidate = {
        "id": 0,
        "summary": " ".join(str(text or "").split())[:MAX_FIELD],
        "severity": str(severity or "")[:40],
        "class": str(vulnclass or "")[:80],
    }
    existing = [_candidate(node) for node in list(existing_nodes)[-MAX_CANDIDATES:]]
    if not existing:
        return neutral
    try:
        if pool is None:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        members = pool.members() or []
        if not members:
            return {**neutral, "reason": "unavailable"}
        reply = pool.complete(
            build_prompt(candidate, existing),
            max_tokens=160,
            members=members,
            task_id="",
            honor_routing=False,
        )
    except Exception as exc:
        return {**neutral, "reason": f"unavailable: {str(exc)[:120]}"}
    verdict = _parse(reply or "", {row["id"] for row in existing})
    confident = verdict["duplicate_id"] > 0 and verdict["confidence"] >= threshold()
    return {
        "duplicate": confident,
        "node_id": verdict["duplicate_id"] if confident else 0,
        "confidence": verdict["confidence"],
        "reason": verdict["reason"],
        "advisory": True,
    }
