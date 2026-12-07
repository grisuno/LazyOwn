"""Per-task coverage ledger ported from the LazyOwn planning contract.

The planner and the workers record what surface was examined for which risk
class, including negative results, so an absent finding is never mistaken for a
clean target. Records are appended to ``coverage_<task>.jsonl`` in the loop
store; rendering is pure and bounded.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from modules.loop import paths as loop_paths

OUTCOMES = (
    "reported",
    "no_issue_found",
    "ruled_out",
    "not_applicable",
    "needs_follow_up",
)
_OUTCOME_SET = set(OUTCOMES)


def _ledger_path(task_id: str) -> Path:
    """Return the per-task ledger path."""
    return loop_paths.store_path(f"coverage_{task_id}.jsonl")


def record(
    task_id: str,
    surface: str,
    risk_area: str,
    outcome: str,
    evidence: str = "",
    reason: str = "",
    worker: str = "",
    intent_id: int = 0,
) -> dict:
    """Append one coverage record and return it.

    Args:
        task_id: Task identifier.
        surface: URL, endpoint, parameter, host or feature examined.
        risk_area: Risk class (for example ``sqli`` or ``xss``).
        outcome: One of :data:`OUTCOMES`.
        evidence: Fact/intent/traffic reference that shows the test.
        reason: Why a ruled-out / not-applicable result holds.
        worker: Worker identity.
        intent_id: Intent the observation belongs to.

    Returns:
        The normalised record.

    Raises:
        ValueError: When the surface, risk area or outcome is invalid.
    """
    body = str(surface or "").strip()
    risk = str(risk_area or "").strip().lower()
    result = str(outcome or "").strip().lower()
    if not body or not risk:
        raise ValueError("surface and risk_area are required")
    if result not in _OUTCOME_SET:
        result = "needs_follow_up"
    row = {
        "ts": time.time(),
        "task_id": str(task_id),
        "surface": body[:400],
        "risk_area": risk[:80],
        "outcome": result,
        "evidence": str(evidence or "")[:1200],
        "reason": str(reason or "")[:1200],
        "worker": str(worker or "")[:80],
        "intent_id": int(intent_id or 0),
    }
    path = _ledger_path(task_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    except OSError:
        return row
    return row


def entries(task_id: str, limit: int = 500) -> list[dict]:
    """Return the most recent ledger rows for a task."""
    path = _ledger_path(task_id)
    if not path.exists():
        return []
    rows: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    except OSError:
        return []
    return rows[-max(1, int(limit or 500)) :]


def gaps(rows: list[dict]) -> list[str]:
    """Return human-readable gaps for records missing proof or reason."""
    out: list[str] = []
    for row in rows:
        outcome = str(row.get("outcome", ""))
        label = f"{row.get('surface', '')} [{row.get('risk_area', '')}] {outcome}"
        if outcome == "no_issue_found" and not str(row.get("evidence", "")).strip():
            out.append(f"{label}: missing evidence")
        elif outcome in ("ruled_out", "not_applicable") and not str(row.get("reason", "")).strip():
            out.append(f"{label}: missing reason")
    return out


def render(task_id: str, wrapup: bool = False, max_gaps: int = 25) -> str:
    """Render a compact ledger block for the planner prompt.

    Args:
        task_id: Task identifier.
        wrapup: When true, list the remaining gaps instead of the counters.
        max_gaps: Gap lines to include (bounded).

    Returns:
        A fenced prompt block, or an empty string when nothing was recorded.
    """
    rows = entries(task_id)
    if not rows:
        return ""
    gap_lines = gaps(rows)
    if wrapup:
        if not gap_lines:
            return "\n\n[Coverage ledger] no gaps recorded"
        shown = gap_lines[: max(1, int(max_gaps or 25))]
        tail = f"\n- and {len(gap_lines) - len(shown)} more" if len(gap_lines) > len(shown) else ""
        return (
            f"\n\n[Coverage ledger: remaining gaps at wrap-up ({len(gap_lines)}); these were not "
            "covered and are not clean; prove_goal is still allowed]\n"
            + "\n".join(f"- {line}" for line in shown)
            + tail
        )
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row.get("outcome", ""))] = counts.get(str(row.get("outcome", "")), 0) + 1
    parts = ", ".join(f"{name} {counts[name]}" for name in OUTCOMES if counts.get(name))
    text = f"\n\n[Coverage ledger] entries {len(rows)} ({parts}); gaps {len(gap_lines)}"
    if gap_lines:
        text += "\nTop gaps:\n" + "\n".join(f"- {line}" for line in gap_lines[:3])
        if len(gap_lines) > 3:
            text += "\n..."
    return text
