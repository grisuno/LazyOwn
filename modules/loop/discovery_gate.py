"""Evidence gate before a route or surface may be declared exhausted.

A shallow 404 sweep over a handful of root nouns is not exhaustion. The gate
requires a discovery record with the five checks below before an intent that
claims a route space is exhausted can be queued:

- a real wordlist run (at least 50 entries tested),
- nested path discovery under discovered routes,
- parameter discovery,
- an HTTP method matrix,
- static documentation and JavaScript review.

The record is a normal exploration fact carrying the artifact in its metadata,
so it survives graph persistence, appears in the task brief and can be audited
like any other observation.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

MIN_WORDLIST_ENTRIES = 50
ARTIFACT_SUBTYPE = "discovery_coverage"
_MAX_HOSTS = 16

_CLAIM_RE = re.compile(
    r"(?i)\b(?:"
    r"route(?:\s+space)?\s+(?:is\s+)?exhaust(?:ed|ion)"
    r"|endpoint(?:\s+space)?\s+(?:is\s+)?exhaust(?:ed|ion)"
    r"|surface\s+(?:is\s+)?exhaust(?:ed|ion)"
    r"|exhaust(?:ed|ion)\s+(?:all\s+)?(?:routes?|endpoints?|surface)"
    r"|no\s+(?:more\s+)?(?:api\s+)?(?:routes?|endpoints?)"
    r"|(?:all|404)\s+(?:on\s+)?\d+\s+root\s+nouns?"
    r"|wordlist\s+exhaust(?:ed|ion)"
    r")\b"
)
_URL_RE = re.compile(r"https?://[^\s)>'\"]+", re.IGNORECASE)
_IP_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_HOST_RE = re.compile(r"(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}(?![\w.-])", re.I)
_NON_HOST_SUFFIXES = (
    ".txt",
    ".js",
    ".mjs",
    ".ts",
    ".json",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".go",
    ".py",
    ".sh",
    ".md",
    ".csv",
    ".log",
    ".pdf",
    ".php",
)


def _as_list(value: object) -> list[str]:
    """Normalise a list or comma-separated string into trimmed entries."""
    if value is None:
        return []
    if isinstance(value, str):
        items = re.split(r"[,\n]", value)
    elif isinstance(value, (list, tuple, set)):
        items = [str(item) for item in value]
    else:
        items = [str(value)]
    return [item.strip() for item in items if item and item.strip()]


@dataclass
class DiscoveryArtifact:
    """The five mandatory checks recorded before exhaustion is accepted."""

    wordlist: str = ""
    entries_tested: int = 0
    nested_paths: list[str] = field(default_factory=list)
    parameters_tested: list[str] = field(default_factory=list)
    method_matrix: list[str] = field(default_factory=list)
    static_docs_js_reviewed: list[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, data: object) -> DiscoveryArtifact:
        """Build an artifact from a stored or model-supplied mapping."""
        if not isinstance(data, dict):
            return cls()
        try:
            entries = int(data.get("entries_tested", 0) or 0)
        except (TypeError, ValueError):
            entries = 0
        return cls(
            wordlist=str(data.get("wordlist", "") or "").strip(),
            entries_tested=max(0, entries),
            nested_paths=_as_list(data.get("nested_paths")),
            parameters_tested=_as_list(data.get("parameters_tested")),
            method_matrix=_as_list(data.get("method_matrix")),
            static_docs_js_reviewed=_as_list(data.get("static_docs_js_reviewed")),
        )

    def missing_checks(self) -> list[str]:
        """Return the human-readable list of unfinished checks."""
        missing: list[str] = []
        if not self.wordlist or self.entries_tested < MIN_WORDLIST_ENTRIES:
            missing.append(f"(a) wordlist run with a non-empty wordlist and entries_tested >= {MIN_WORDLIST_ENTRIES}")
        if not self.nested_paths:
            missing.append("(b) nested paths under discovered routes")
        if not self.parameters_tested:
            missing.append("(c) parameters tested")
        if not self.method_matrix:
            missing.append("(d) HTTP method matrix")
        if not self.static_docs_js_reviewed:
            missing.append("(e) static documentation and JavaScript review")
        return missing

    def summary(self) -> str:
        """Return a compact one-line summary for the fact text."""
        return (
            f"wordlist={self.wordlist or '-'}({self.entries_tested}) "
            f"nested={len(self.nested_paths)} params={len(self.parameters_tested)} "
            f"methods={','.join(self.method_matrix) or '-'} "
            f"docs_js={len(self.static_docs_js_reviewed)}"
        )


def is_exhaustion_claim(text: str) -> bool:
    """Return whether an intent claims a route space is exhausted."""
    return bool(_CLAIM_RE.search(str(text or "")))


def _clean_host(value: str) -> str:
    """Lowercase and strip a scheme, path, port or brackets from one host token."""
    host = str(value or "").strip().lower()
    if not host:
        return ""
    if host.startswith(("http://", "https://")):
        try:
            parsed = urlparse(host)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.hostname:
            return parsed.hostname.rstrip(".").lower()
    for index, char in enumerate(host):
        if char in "/?#":
            host = host[:index]
            break
    if host.startswith("[") and "]" in host:
        return host[1 : host.index("]")]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def extract_hosts(text: str) -> list[str]:
    """Extract hostnames and IPs from an exhaustion claim.

    URLs contribute their parsed hostname; bare dotted tokens count unless
    they look like a filename. Order is preserved and duplicates collapse.
    """
    seen: set[str] = set()
    hosts: list[str] = []

    def _add(value: str) -> None:
        host = _clean_host(value)
        if not host or host in seen or len(hosts) >= _MAX_HOSTS:
            return
        seen.add(host)
        hosts.append(host)

    raw = str(text or "")
    for match in _URL_RE.findall(raw):
        try:
            hostname = urlparse(match.rstrip(".,;:'\")")).hostname or ""
        except ValueError:
            hostname = ""
        if hostname:
            _add(hostname)
    for match in _IP_RE.findall(raw):
        _add(match)
    for match in _HOST_RE.findall(raw):
        token = match.lower()
        if token.endswith(_NON_HOST_SUFFIXES):
            continue
        _add(token)
    return hosts


def _artifacts(graph) -> list[tuple[int, str, DiscoveryArtifact]]:
    """Return stored discovery artifacts as ``(node_id, host, artifact)``."""
    rows: list[tuple[int, str, DiscoveryArtifact]] = []
    try:
        facts = graph.list("fact")
    except Exception:
        return rows
    for node in facts:
        meta = getattr(node, "meta", {}) or {}
        if str(meta.get("subtype", "")) != ARTIFACT_SUBTYPE:
            continue
        host = _clean_host(str(meta.get("host", "")))
        if not host:
            continue
        rows.append((int(getattr(node, "node_id", 0) or 0), host, DiscoveryArtifact.from_mapping(meta.get("artifact"))))
    return rows


def complete_hosts(graph) -> set[str]:
    """Return hosts whose latest artifact passes every check."""
    complete: set[str] = set()
    for _node_id, host, artifact in _artifacts(graph):
        if not artifact.missing_checks():
            complete.add(host)
    return complete


def record(graph, host: str, artifact: DiscoveryArtifact, activity=None, surface: str = "") -> object:
    """Persist one discovery artifact as an exploration fact.

    Args:
        graph: Task exploration graph.
        host: Host or surface the artifact covers.
        artifact: Completed checks.
        activity: Optional activity log for an operator-visible row.
        surface: Optional URL or feature label.

    Returns:
        The created fact node.

    Raises:
        ValueError: The host is empty.
    """
    clean = _clean_host(host) or _clean_host(surface)
    if not clean:
        raise ValueError("host is required")
    node = graph.add_node(
        "fact",
        f"discovery coverage {clean}: {artifact.summary()}"[:600],
        state="done",
        meta={
            "subtype": ARTIFACT_SUBTYPE,
            "host": clean,
            "surface": str(surface or "")[:300],
            "artifact": asdict(artifact),
            "agent": True,
        },
    )
    if activity is not None:
        try:
            activity.emit("agent", "discovery", f"{clean}: {artifact.summary()}", intent_id=0)
        except Exception:
            pass
    return node


def check(graph, text: str) -> tuple[bool, str]:
    """Decide whether an intent may claim exhaustion.

    Args:
        graph: Task exploration graph.
        text: Intent summary.

    Returns:
        ``(True, "")`` when the intent makes no claim or every claimed host is
        covered; otherwise ``(False, refusal)``.
    """
    if not is_exhaustion_claim(text):
        return True, ""
    hosts = extract_hosts(text)
    if not hosts:
        return (
            False,
            "rejected: an exhaustion claim must name the host so discovery coverage can be verified",
        )
    complete = complete_hosts(graph)
    uncovered = [host for host in hosts if host not in complete]
    if not uncovered:
        return True, ""
    stored = {host: artifact for _node_id, host, artifact in _artifacts(graph)}
    details: list[str] = []
    for host in uncovered:
        missing = (
            stored[host].missing_checks()
            if host in stored
            else [
                "(a) wordlist run",
                "(b) nested paths",
                "(c) parameters tested",
                "(d) HTTP method matrix",
                "(e) static docs/JS review",
            ]
        )
        details.append(f"{host}: " + "; ".join(missing))
    return (
        False,
        "rejected: route-space exhaustion needs a complete discovery record first. "
        + " | ".join(details)
        + ". Run the checks, then call record_discovery_coverage.",
    )


def render(graph, host: str = "") -> str:
    """Render stored artifacts and their missing checks as JSON."""
    wanted = _clean_host(host)
    rows = []
    for node_id, row_host, artifact in _artifacts(graph):
        if wanted and row_host != wanted:
            continue
        rows.append(
            {
                "node_id": node_id,
                "host": row_host,
                "summary": artifact.summary(),
                "missing": artifact.missing_checks(),
            }
        )
    return json.dumps({"host": wanted, "count": len(rows), "artifacts": rows}, ensure_ascii=False)[:3000]


def enabled() -> bool:
    """Return whether the gate is enabled by loop-intel configuration."""
    try:
        from modules import orchestrator_config

        return bool(orchestrator_config.loop_intel_config("discovery_gate").get("enabled", True))
    except Exception:
        return True
