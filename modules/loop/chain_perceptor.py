"""Deterministic unlocked-chain perceptor over the exploration graph.

Fixed precondition -> next-hop rules infer multi-step follow-ups from observed
facts, declared findings and the capability ledger without calling an LLM or
reading plaintext secrets. Each chain is an intent direction, not a command;
the planner still applies scope, dedupe, fact gates and worker preflight.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from modules.loop import capabilities
from modules.loop.finding_class import class_for_finding

MAX_CHAINS = 6
MAX_EVIDENCE = 3
_HOST_RE = re.compile(r"\b(?:(?:\d{1,3}\.){3}\d{1,3}|(?:[a-z0-9-]+\.)+[a-z]{2,63})\b", re.IGNORECASE)
_API_MARKERS = ("/api/", "order_id", "user_id", "account_id", "invoice", "object id", "graphql", "/v1/", "/v2/")
_AUTH_MARKERS = ("admin", "staff", "moderator", "privileged", "session cookie", "csrf")
_AI_MARKERS = (
    "rag",
    "llm",
    "mcp",
    "chatbot",
    "prompt injection",
    "system prompt",
    "chat completion",
    "embeddings",
    "tools/list",
    "copilot",
    "ai assistant",
)
_UPLOAD_MARKERS = ("upload", "multipart/form-data", "avatar", "attachment")


@dataclass(frozen=True)
class Chain:
    """One deterministic multi-step lead derived from graph evidence."""

    rule_id: str
    priority: int
    host: str
    preconditions: tuple[str, ...]
    next_action: str
    evidence_node_ids: tuple[int, ...] = ()
    intent_summary: str = ""

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-safe mapping."""
        data = asdict(self)
        data["preconditions"] = list(self.preconditions)
        data["evidence_node_ids"] = list(self.evidence_node_ids)
        return data


def _meta(node: Any) -> dict[str, Any]:
    value = getattr(node, "meta", None)
    return dict(value or {}) if isinstance(value, dict) else {}


def _text(node: Any) -> str:
    return str(getattr(node, "text", "") or "")


def _node_id(node: Any) -> int:
    return int(getattr(node, "node_id", 0) or 0)


def _host_in(text: str, meta: dict[str, Any]) -> str:
    for key in ("host", "target", "ip", "domain"):
        value = str(meta.get(key, "") or "").strip().lower()
        if value:
            return value
    match = _HOST_RE.search(str(text or ""))
    return match.group(0).lower() if match else ""


def _contains(text: str, markers: tuple[str, ...]) -> bool:
    low = str(text or "").lower()
    for marker in markers:
        if marker.isalnum() and marker.isascii():
            if re.search(rf"\b{re.escape(marker)}\b", low):
                return True
        elif marker in low:
            return True
    return False


def _active(node: Any) -> bool:
    return str(getattr(node, "state", "") or "").strip().lower() not in ("superseded", "dismissed", "deleted")


def _open_texts(graph: Any) -> list[str]:
    return [
        _text(node).lower()
        for node in graph.list("intent")
        if str(getattr(node, "state", "") or "").lower() in ("open", "pending", "running")
    ]


def _already_open(open_texts: list[str], host: str, keywords: tuple[str, ...]) -> bool:
    for text in open_texts:
        if host and host not in text:
            continue
        for keyword in keywords:
            key = str(keyword or "").strip().lower()
            if not key:
                continue
            if key.replace("_", "").isalnum() and key.isascii():
                if re.search(rf"\b{re.escape(key)}\b", text):
                    return True
            elif key in text:
                return True
    return False


def _classify_finding(node: Any) -> str:
    meta = _meta(node)
    declared = str(meta.get("vulnclass", "") or "").strip().lower()
    cls = class_for_finding(meta, _text(node))
    if declared:
        if declared in ("ssrf", "upload", "bola", "idor", "open_redirect"):
            return declared
        if cls:
            return cls
    text = _text(node).lower()
    if "ssrf" in text or "server-side request forgery" in text:
        return "ssrf"
    if "upload" in text:
        return "upload"
    if cls:
        return cls
    return ""


def perceive(
    graph: Any,
    *,
    credentials: list[dict[str, Any]] | None = None,
    max_chains: int = MAX_CHAINS,
) -> list[Chain]:
    """Derive deterministic unlocked chains from one task graph.

    Args:
        graph: Exploration graph exposing ``list(kind)``.
        credentials: Optional credential metadata rows; only domain/user
            counts are read, never secrets.
        max_chains: Maximum chains returned.

    Returns:
        Chains sorted by descending priority and deterministic tie-breakers.
    """
    facts = list(graph.list("fact") or [])
    findings = list(graph.list("finding") or [])
    open_texts = _open_texts(graph)
    held: list[tuple[int, dict[str, Any]]] = []
    required: list[tuple[int, dict[str, Any]]] = []
    surfaces: dict[str, dict[str, list[int]]] = {"api_objects": {}, "auth_admin": {}, "ai_llm_mcp": {}, "upload": {}}
    vulns: dict[str, dict[str, list[int]]] = {}

    def add_surface(kind: str, host: str, node_id: int) -> None:
        bucket = surfaces[kind].setdefault(host, [])
        if node_id and node_id not in bucket and len(bucket) < MAX_EVIDENCE:
            bucket.append(node_id)

    for node in facts:
        if not _active(node):
            continue
        if capabilities.is_capability(node):
            payload = capabilities.node_payload(node)
            if payload["status"] == "held" and payload["verified"]:
                held.append((_node_id(node), payload))
            elif payload["status"] == "required":
                required.append((_node_id(node), payload))
            continue
        meta = _meta(node)
        if str(meta.get("confidence", "observed") or "observed").lower() == "inferred":
            continue
        if str(meta.get("source", "")).lower() in ("target_response", "dnslog"):
            continue
        text = _text(node)
        if not text.strip():
            continue
        host = _host_in(text, meta)
        low = text.lower()
        if any(marker in low for marker in _API_MARKERS):
            add_surface("api_objects", host, _node_id(node))
        if any(marker in low for marker in _AUTH_MARKERS):
            add_surface("auth_admin", host, _node_id(node))
        if _contains(low, _AI_MARKERS):
            add_surface("ai_llm_mcp", host, _node_id(node))
        if any(marker in low for marker in _UPLOAD_MARKERS):
            add_surface("upload", host, _node_id(node))

    for node in findings:
        if not _active(node):
            continue
        meta = _meta(node)
        status = str(meta.get("status", "") or "").lower()
        if status in ("false_positive", "duplicate", "ignored"):
            continue
        cls = _classify_finding(node)
        if not cls:
            continue
        host = _host_in(_text(node), meta)
        bucket = vulns.setdefault(cls, {}).setdefault(host, [])
        if _node_id(node) and _node_id(node) not in bucket and len(bucket) < MAX_EVIDENCE:
            bucket.append(_node_id(node))

    users_by_domain: dict[str, set[str]] = {}
    for row in credentials or []:
        if not isinstance(row, dict):
            continue
        domain = str(row.get("domain", "") or row.get("host", "") or "").strip().lower()
        user = str(row.get("username", "") or row.get("user", "") or "").strip()
        if domain and user:
            users_by_domain.setdefault(domain, set()).add(user)

    chains: list[Chain] = []

    def add(rule: str, priority: int, host: str, preconds: list[str], action: str, evidence: list[int]) -> None:
        chains.append(
            Chain(
                rule_id=rule,
                priority=priority,
                host=host,
                preconditions=tuple(preconds),
                next_action=action,
                evidence_node_ids=tuple(evidence[:MAX_EVIDENCE]),
                intent_summary=action,
            )
        )

    if held and required:
        held_id, held_cap = held[0]
        for req_id, req_cap in required:
            kws = tuple(
                item
                for item in (str(req_cap.get("verb", "")).lower(), str(req_cap.get("object", "")).lower())
                if item
            )
            if not kws or _already_open(open_texts, "", kws):
                continue
            host = _host_in(
                f"{req_cap.get('object', '')} {req_cap.get('evidence', '')} {held_cap.get('object', '')}",
                {"host": req_cap.get("host", "")},
            )
            add(
                "capability_bridge",
                95,
                host,
                [
                    f"held_verified({held_cap.get('holder')}:{held_cap.get('verb')}:{held_cap.get('object')})",
                    f"required({req_cap.get('holder')}:{req_cap.get('verb')}:{req_cap.get('object')})",
                ],
                f"chain held capability {held_cap.get('verb')} on {held_cap.get('object')} toward "
                f"required capability {req_cap.get('verb')} on {req_cap.get('object')}",
                [held_id, req_id],
            )
            break

    def has_rce(host: str) -> bool:
        return bool(host and (vulns.get("shell", {}).get(host) or vulns.get("rce", {}).get(host)))

    for host, ids in (vulns.get("file_read", {}) or {}).items():
        if has_rce(host) or _already_open(open_texts, host, (".env", "secret_key", "environ", "session forge")):
            continue
        add(
            "lfi_to_secret_or_rce",
            90,
            host,
            [f"vuln_confirmed(file_read, {host or 'unknown_host'})"],
            f"chain file read on {host or 'the target'} to inspect app config, signing secrets "
            "(.env, framework SECRET_KEY, /proc/self/environ) and test session forgery or RCE",
            ids,
        )
    for host, ids in (vulns.get("ssrf", {}) or {}).items():
        if has_rce(host) or _already_open(open_texts, host, ("metadata", "internal port", "ssrf pivot")):
            continue
        add(
            "ssrf_to_internal_pivot",
            88,
            host,
            [f"vuln_confirmed(ssrf, {host or 'unknown_host'})"],
            f"chain SSRF on {host or 'the target'} to enumerate authorized internal services, "
            "local admin APIs, or cloud metadata endpoints reachable from the target",
            ids,
        )
    for host, ids in (vulns.get("sqli", {}) or {}).items():
        if has_rce(host) or _already_open(open_texts, host, ("sqli escalate", "dump credential", "auth bypass")):
            continue
        add(
            "sqli_to_auth_or_exec",
            86,
            host,
            [f"vuln_confirmed(sqli, {host or 'unknown_host'})"],
            f"chain confirmed SQLi on {host or 'the target'} to test authentication bypass, "
            "privileged token/hash extraction, or database file read/write escalation",
            ids,
        )
    for host, users in users_by_domain.items():
        if len(users) < 2 or vulns.get("bola", {}).get(host) or vulns.get("idor", {}).get(host):
            continue
        if _already_open(open_texts, host, ("bola", "idor", "diff_identity", "object_flow")):
            continue
        ids = surfaces["api_objects"].get(host) or surfaces["api_objects"].get("") or []
        if not ids:
            continue
        add(
            "multi_account_bola_matrix",
            84,
            host,
            [f"multi_account({host}, count={len(users)})", f"surface(api_objects, {host})"],
            f"run cross-identity BOLA/IDOR checks on {host}: harvest object IDs created by actor A "
            "and replay object routes under actor B and anon, verifying with diff_identity",
            ids,
        )
    for host, ids in (vulns.get("xss", {}) or {}).items():
        if _already_open(open_texts, host, ("account takeover", "session hijack", "csrf chain")):
            continue
        auth_ids = surfaces["auth_admin"].get(host) or surfaces["auth_admin"].get("") or []
        if not auth_ids:
            continue
        add(
            "xss_to_privileged_action",
            80,
            host,
            [f"vuln_confirmed(xss, {host or 'unknown_host'})", f"surface(auth_admin, {host})"],
            f"chain XSS on {host or 'the target'} with authenticated/admin actions (CSRF token read, "
            "email/password change, or admin state mutation) to prove account takeover impact",
            list(ids) + list(auth_ids[:1]),
        )
    for host, ids in (vulns.get("upload", {}) or {}).items():
        if has_rce(host) or _already_open(open_texts, host, ("polyglot", "webshell", "stored xss")):
            continue
        add(
            "upload_to_exec_or_xss",
            78,
            host,
            [f"vuln_confirmed(upload, {host or 'unknown_host'})"],
            f"chain file upload on {host or 'the target'} to test extension/MIME bypass, path traversal "
            "in filename, SVG/HTML stored XSS, or server-side execution",
            ids,
        )
    for host, ids in surfaces["ai_llm_mcp"].items():
        if _already_open(open_texts, host, ("prompt injection", "mcp", "rag", "ai_surface")):
            continue
        add(
            "ai_surface_oob_chain",
            75,
            host,
            [f"surface(ai_llm_mcp, {host or 'unknown_host'})"],
            f"test AI/RAG/MCP surface on {host or 'the target'} for indirect prompt injection, "
            "cross-tenant RAG isolation, MCP tool authorization, and deterministic OOB exfil via dnslog",
            ids,
        )

    chains.sort(key=lambda item: (-item.priority, item.rule_id, item.host, item.next_action))
    return chains[: max(1, int(max_chains or MAX_CHAINS))]


def render_block(chains: list[Chain], limit: int = MAX_CHAINS) -> str:
    """Render unlocked chains as a bounded planner prompt section."""
    rows = list(chains or [])[: max(1, int(limit or MAX_CHAINS))]
    if not rows:
        return ""
    lines = ["[Unlocked chains (deterministic precondition -> next-hop leads; verify within scope before acting)]"]
    for chain in rows:
        evidence = ",".join(f"#{node_id}" for node_id in chain.evidence_node_ids)
        suffix = f" evidence={evidence}" if evidence else ""
        lines.append(f"- {chain.rule_id} p{chain.priority} {chain.host or 'hostless'}: {chain.next_action}{suffix}")
    return "\n".join(lines)


def query_graph(graph: Any, credentials: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Return operator-facing chain rows and rendered block."""
    chains = perceive(graph, credentials=credentials)
    return {
        "count": len(chains),
        "chains": [chain.as_dict() for chain in chains],
        "rendered": render_block(chains),
    }


__all__ = ["Chain", "MAX_CHAINS", "perceive", "query_graph", "render_block"]
