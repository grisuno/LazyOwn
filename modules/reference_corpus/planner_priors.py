"""Tool-class yield priors for the planner.

Replay indexes and the loop's verb ledger become Beta-smoothed success
rates per leading verb, the same tool-class vocabulary the planner ranks.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import save_json
from modules.reference_corpus.ingestion import iter_raw_lines
from modules.reference_corpus.priors import _beta_mean

_FAILURE_TAIL_CHARS = 600
_FAILURE_MARKERS: tuple[str, ...] = (
    "connection refused",
    "could not connect",
    "failed",
    "error",
    "denied",
    "not found",
    "timed out",
    "no route to host",
    "invalid",
    "exception",
    "traceback",
    "locked",
    "unreachable",
)
_ZERO_FAILURE_RE = re.compile(r"\b(?:0|no|zero)\s+(?:errors?|failures?|failed|warnings?)\b")


def _read_replay_rows(path: Path) -> Iterator[dict[str, Any]]:
    for line in iter_raw_lines(path):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and str(data.get("command", "") or ""):
            yield data


def _command_failed(output: str) -> bool:
    """Return True when the tail of an output reports a terminal failure.

    Warnings that appear mid-output (a Kerberos TGT warning followed by a
    successful NTLM fallback) must not turn a successful command into a
    failed one, so the marker scan is confined to the final lines plus a
    few unambiguous whole-output signals. Explicit zero-count phrases
    ("0 errors", "no failures") are removed first so a clean summary is
    not read as a failure.

    Args:
        output: Captured command output.

    Returns:
        True when the command looks failed.
    """
    lowered = str(output or "").lower()
    cleaned = _ZERO_FAILURE_RE.sub("", lowered)
    tail = cleaned.strip()[-_FAILURE_TAIL_CHARS:]
    if any(marker in tail for marker in _FAILURE_MARKERS):
        return True
    return bool(
        re.search(
            r"(exit (code|status)[: ]+[1-9]|command not found|traceback \(most recent call last\))",
            lowered,
        )
    )


def command_failed(output: str) -> bool:
    """Public wrapper around the shared output failure classifier.

    Args:
        output: Captured command output.

    Returns:
        True when the output tail carries a terminal failure signature.
    """
    return _command_failed(output)


def planner_priors_from_replay(path: Path) -> dict[str, Any]:
    """Derive tool-class yield priors from a replay index.

    Each command's leading verb becomes the tool class the planner ranks
    on. The prior is the Beta(1, 1) posterior mean over observed
    successes, so small samples stay near neutral.

    Args:
        path: Replay JSONL with ``command`` and ``output``.

    Returns:
        ``reference-planner-priors/v1`` with ``classes`` and ``samples``.
    """
    counts: dict[str, list[int]] = {}
    for row in _read_replay_rows(Path(path)):
        verb = str(row.get("command", "")).split()[0].lower()
        if not verb:
            continue
        bucket = counts.setdefault(verb, [0, 0])
        bucket[0] += 1
        if not _command_failed(str(row.get("output", "") or "")):
            bucket[1] += 1
    classes = {name: round(_beta_mean(ok, total), 4) for name, (total, ok) in sorted(counts.items())}
    return {
        "schema": "reference-planner-priors/v1",
        "classes": classes,
        "samples": {name: total for name, (total, _ok) in sorted(counts.items())},
    }


def planner_priors_from_verb_priors(path: Path) -> dict[str, Any]:
    """Derive tool-class priors from the loop's verb outcome ledger.

    Args:
        path: ``verb_priors.json`` mapping phase -> stack -> verb -> counts.

    Returns:
        ``reference-planner-priors/v1`` with Beta-smoothed class values.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    totals: dict[str, list[int]] = {}
    if isinstance(data, dict):
        for section in data.values():
            if not isinstance(section, Mapping):
                continue
            for verbs in section.values():
                if not isinstance(verbs, Mapping):
                    continue
                for verb, stats in verbs.items():
                    if not isinstance(stats, Mapping):
                        continue
                    try:
                        total = int(stats.get("total", 0) or 0)
                        success = int(stats.get("success", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if total <= 0:
                        continue
                    bucket = totals.setdefault(str(verb), [0, 0])
                    bucket[0] += total
                    bucket[1] += success
    classes = {verb: round(_beta_mean(success, total), 4) for verb, (total, success) in sorted(totals.items())}
    return {
        "schema": "reference-planner-priors/v1",
        "source": "verb_priors",
        "classes": classes,
        "samples": {verb: total for verb, (total, _success) in sorted(totals.items())},
    }


def write_planner_priors(priors: Mapping[str, Any], path: Path) -> Path:
    """Persist planner priors atomically.

    Args:
        priors: Planner prior mapping.
        path: Destination JSON.

    Returns:
        The written path.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, dict(priors))
    return destination
