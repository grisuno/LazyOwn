"""Scoped observation blind spots from fact metadata.

Ported from ARTEX: a negative observation carries an explicit
``observation_scope`` with ``untested_dimensions``; those remain visible to
the planner even after the recent-facts window moves on, until a newer
verified/negative observation on the same scope resolves them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

MAX_SCAN_FACTS = 500
MAX_ITEMS = 12
MAX_DIMS = 8
TERMINAL_SKIP_STATES = frozenset({"superseded", "dismissed", "deleted"})
CONCLUSIVE_OUTCOMES = frozenset({"verified", "negative"})
MAX_FIELD_CHARS = 160
STANDARD_DIMENSIONS = (
    "sqli",
    "xss",
    "csrf",
    "idor",
    "ssrf",
    "ssti",
    "xxe",
    "path_traversal",
    "auth_bypass",
    "rate_limit",
    "lockout",
    "default_creds",
)
NEGATIVE_MARKERS = (
    "not found",
    "not vulnerable",
    "no issue",
    "no luck",
    "negative",
    "failed",
    "denied",
    "forbidden",
    "unauthorized",
    "blocked",
    "unreachable",
    "absent",
    "404",
    "401",
    "403",
)
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_METHOD_RE = re.compile(r"(?:-X|--request)\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Blindspot:
    fact_id: int
    outcome: str
    host: str = ""
    path: str = ""
    method: str = ""
    actor: str = ""
    untested: tuple[str, ...] = field(default_factory=tuple)

    def line(self) -> str:
        scope = " ".join(
            part for part in (
                f"host={self.host}" if self.host else "",
                f"path={self.path}" if self.path else "",
                f"method={self.method}" if self.method else "",
                f"actor={self.actor}" if self.actor else "",
                f"outcome={self.outcome}" if self.outcome else "",
            ) if part
        )
        dims = "; ".join(self.untested[:MAX_DIMS])
        return f"- fact #{self.fact_id} ({scope}): untested: {dims}"[:300]


def _clean(value: Any, limit: int = MAX_FIELD_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def _scope_key(scope: dict[str, Any]) -> tuple[str, bool]:
    host = _clean(scope.get("host", "")).lower()
    path = _clean(scope.get("path", ""))
    method = _clean(scope.get("method", "")).upper()
    actor = _clean(scope.get("actor", ""))
    if not host and not path:
        return "", False
    return f"{host}\x00{path}\x00{method}\x00{actor}", True


def _dims(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",")]
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[str] = []
    for item in raw:
        text = _clean(item)
        if text and text not in out:
            out.append(text)
    return tuple(out[:MAX_DIMS])



def _context_from_text(text: str, transcripts: Any) -> tuple[str, str, str]:
    """Extract host, path and HTTP method from transcripts or text."""
    commands = [str(cmd or "") for cmd, _out in list(transcripts or [])[-8:]]
    pool = list(reversed(commands)) + [str(text or "")]
    for chunk in pool:
        match = _URL_RE.search(chunk)
        if not match:
            continue
        url = match.group(0).rstrip(").,;'\"")
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        host = (parts.hostname or "").strip()
        path = (parts.path or "/")[:200]
        method = ""
        method_match = _METHOD_RE.search(chunk)
        if method_match:
            method = method_match.group(1).upper()
        elif re.search(r"(?:^|\s)(?:-d|--data(?:-raw|-binary)?)\s", chunk):
            method = "POST"
        elif host:
            method = "GET"
        return host, path, method
    return "", "", ""


def derive_scope(text: str = "", transcripts: Any = None, explicit: Any = None) -> dict[str, Any]:
    """Build observation_scope automatically when the model omitted it.

    Args:
        text: Fact text / observation summary.
        transcripts: Recent ``(command, output)`` transcript pairs.
        explicit: Optional model-supplied scope mapping.

    Returns:
        Scope mapping with host/path/method context, inferred outcome and
        standard untested dimensions when not explicitly supplied. Empty
        mapping when no host/path can be derived and nothing was explicit.
    """
    scope: dict[str, Any] = dict(explicit) if isinstance(explicit, dict) else {}
    host, path, method = _context_from_text(text, transcripts)
    if host and not scope.get("host"):
        scope["host"] = host[:160]
    if path and not scope.get("path"):
        scope["path"] = path[:200]
    if method and not scope.get("method"):
        scope["method"] = method[:10]
    combined = " ".join(
        [str(text or "")]
        + [str(cmd or "") for cmd, _out in list(transcripts or [])[-8:]]
        + [str(_out or "") for _cmd, _out in list(transcripts or [])[-8:]]
    ).lower()
    if not scope.get("outcome"):
        scope["outcome"] = "negative" if any(marker in combined for marker in NEGATIVE_MARKERS) else "observed"
    if not _dims(scope.get("untested_dimensions")) and (scope.get("host") or scope.get("path")):
        dims = [
            dim
            for dim in STANDARD_DIMENSIONS
            if dim not in combined and dim.replace("_", " ") not in combined and dim.replace("_", "-") not in combined
        ]
        if dims:
            scope["untested_dimensions"] = dims[:MAX_DIMS]
    return {key: value for key, value in scope.items() if value not in ("", None)}


def collect(facts: list[Any], limit: int = MAX_ITEMS) -> list[Blindspot]:
    """Return newest unique blind spots from exploration facts.

    Args:
        facts: Exploration graph fact nodes.
        limit: Maximum items returned, clamped to 1..12.

    Returns:
        Newest unique blind spots.
    """
    cap = max(1, min(MAX_ITEMS, int(limit or MAX_ITEMS)))
    seen: set[str] = set()
    out: list[Blindspot] = []
    for node in reversed(list(facts or [])[:MAX_SCAN_FACTS]):
        if str(getattr(node, "state", "")) in TERMINAL_SKIP_STATES:
            continue
        meta = getattr(node, "meta", {}) or {}
        scope = meta.get("observation_scope")
        if not isinstance(scope, dict):
            continue
        key, comparable = _scope_key(scope)
        dims = _dims(scope.get("untested_dimensions"))
        outcome = _clean(scope.get("outcome", "") or meta.get("outcome", ""), 40).lower()
        if not dims:
            if comparable and outcome in CONCLUSIVE_OUTCOMES:
                seen.add(key)
            continue
        if comparable and key in seen:
            continue
        if comparable and outcome in CONCLUSIVE_OUTCOMES:
            seen.add(key)
        out.append(
            Blindspot(
                fact_id=int(getattr(node, "node_id", 0) or 0),
                outcome=outcome,
                host=_clean(scope.get("host", "")),
                path=_clean(scope.get("path", "")),
                method=_clean(scope.get("method", "")),
                actor=_clean(scope.get("actor", "")),
                untested=dims,
            )
        )
        if len(out) >= cap:
            break
    return out


def render(rows: list[Blindspot]) -> str:
    """Render blind spots as a bounded prompt block."""
    if not rows:
        return ""
    lines = [
        "\n\n[Scoped observation blind spots (declared observation_scope.untested_dimensions only; "
        "not reconciled against the coverage ledger)]:"
    ]
    lines.extend(row.line() for row in rows)
    return "\n".join(lines)[:1400]


def planner_block(task_id: str, graph=None, limit: int = MAX_ITEMS) -> str:
    """Render observation blind spots for one task graph."""
    try:
        if graph is None:
            from modules.lazy_loop import ExplorationGraph

            graph = ExplorationGraph(str(task_id))
        return render(collect(graph.list("fact"), limit=limit))
    except Exception:
        return ""


__all__ = ["Blindspot", "collect", "derive_scope", "planner_block", "render"]
