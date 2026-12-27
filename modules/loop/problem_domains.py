"""Problem-domain coverage matrix for scoped assets.

Every HTTP asset carries the nine problem domains; host-only assets carry the
service-surface and exposure checks. A domain counts as tested only when a
fact or finding anchored to that asset names it, including a negative result
such as "tested SQL injection, not injectable". Missing means "not examined
yet", never "vulnerable".
"""

from __future__ import annotations

from typing import Any

DOMAINS: tuple[str, ...] = (
    "authentication",
    "access_control",
    "injection",
    "xss",
    "ssrf",
    "file_deserialization",
    "business_logic",
    "exposure",
    "service_surface",
)
HOST_DOMAINS: tuple[str, ...] = ("service_surface", "exposure")
HTTP_KINDS = frozenset({"app", "endpoint", "url", "http", "https"})
HOST_KINDS = frozenset({"root_domain", "subdomain", "ip", "service", "host"})

_DOMAIN_ALIASES: dict[str, tuple[str, ...]] = {
    "authentication": (
        "authentication",
        "auth",
        "login",
        "session",
        "jwt",
        "password",
        "default credential",
        "mfa",
        "2fa",
    ),
    "access_control": (
        "access control",
        "authorization",
        "authz",
        "idor",
        "bola",
        "bfla",
        "privilege",
        "permission",
        "rbac",
        "csrf",
    ),
    "injection": (
        "injection",
        "sqli",
        "sql injection",
        "sqlmap",
        "command injection",
        "rce",
        "ssti",
        "ldap injection",
        "xpath",
        "xxe",
        "nosql",
        "template injection",
    ),
    "xss": ("xss", "cross-site scripting", "cross site scripting", "stored xss", "reflected xss", "dom xss"),
    "ssrf": ("ssrf", "server-side request forgery", "server side request forgery"),
    "file_deserialization": (
        "file upload",
        "upload",
        "lfi",
        "rfi",
        "path traversal",
        "directory traversal",
        "deserialization",
        "deserialisation",
        "file inclusion",
        "arbitrary file",
        "insecure deserialization",
    ),
    "business_logic": (
        "business logic",
        "logic flaw",
        "race condition",
        "workflow",
        "price manipulation",
        "coupon",
        "payment",
        "rate limit",
    ),
    "exposure": (
        "exposure",
        "information disclosure",
        "info disclosure",
        "sensitive file",
        "source map",
        "source-map",
        "misconfiguration",
        "config",
        "backup",
        "directory listing",
        "error disclosure",
        "debug",
    ),
    "service_surface": (
        "service",
        "service surface",
        "port",
        "banner",
        "version",
        "tls",
        "ssl",
        "cipher",
        "protocol",
        "nmap",
        "open port",
    ),
}
_NEGATIVE_MARKERS = ("not injectable", "not vulnerable", "no issue", "ruled out", "no finding", "false positive", "negative")


def domains_for_kind(kind: str) -> tuple[str, ...]:
    """Return the problem domains tracked for one asset kind."""
    value = str(kind or "").strip().lower()
    if value in HTTP_KINDS:
        return DOMAINS
    if value in HOST_KINDS:
        return HOST_DOMAINS
    return DOMAINS


def domains_in_text(text: str) -> list[str]:
    """Return every problem domain named by *text* (deterministic keyword match)."""
    lowered = str(text or "").lower()
    found: list[str] = []
    for domain in DOMAINS:
        if any(alias in lowered for alias in _DOMAIN_ALIASES[domain]):
            found.append(domain)
    return found


def _scope(store, task_id: str) -> list[dict]:
    if store is None:
        return []
    try:
        return list((store.get(task_id) or {}).get("scope", []) or [])
    except Exception:
        return []


def _scoped_assets(assets, scope: list[dict], task_id: str) -> list[Any]:
    try:
        items = assets.scoped(scope) if scope else assets.list()
    except Exception:
        try:
            items = assets.list()
        except Exception:
            items = []
    if scope:
        return list(items)
    try:
        task_items = assets.scoped_for(task_id) if hasattr(assets, "scoped_for") else None
        if task_items:
            return list(task_items)
    except Exception:
        pass
    return list(items)


def _ledger_rows(task_id: str) -> list[dict]:
    try:
        from modules.loop import coverage_ledger

        return coverage_ledger.entries(task_id)
    except Exception:
        return []


def _match_surface(row: dict, asset_value: str) -> bool:
    surface = str(row.get("surface", "")).lower()
    value = str(asset_value or "").lower()
    if not surface or not value:
        return False
    return surface == value or value in surface or surface in value


def _tested_domains_for_asset(asset, graph, ledger_rows: list[dict], task_id: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Return tested domains with evidence and latest outcome per domain."""
    evidence: dict[str, list[str]] = {}
    outcomes: dict[str, str] = {}
    anchored_ids: list[int] = []
    try:
        anchored_ids = list(graph.anchored_nodes(int(asset.asset_id)))
    except Exception:
        anchored_ids = []
    for node_id in anchored_ids:
        try:
            node = graph.nodes.get(int(node_id))
        except Exception:
            node = None
        if node is None:
            continue
        text = str(getattr(node, "text", "") or "")
        if getattr(node, "kind", "") not in ("fact", "finding"):
            continue
        matched = domains_in_text(text)
        if not matched:
            continue
        for domain in matched:
            evidence.setdefault(domain, []).append(f"node:{node_id}")
            outcomes[domain] = "observed"
    value = str(getattr(asset, "value", "") or "")
    for row in ledger_rows:
        if not _match_surface(row, value):
            continue
        risk = str(row.get("risk_area", "")).lower()
        matched = [domain for domain in DOMAINS if domain == risk or risk in _DOMAIN_ALIASES.get(domain, ())]
        for domain in matched:
            if domain not in domains_for_kind(str(getattr(asset, "kind", "") or "")):
                continue
            evidence.setdefault(domain, []).append(f"coverage:{row.get('outcome', '')}")
            outcomes[domain] = str(row.get("outcome", ""))
    return evidence, outcomes


def matrix(task_id: str, graph, assets, store=None, scope: list[dict] | None = None) -> dict[str, Any]:
    """Return the per-asset problem-domain coverage matrix.

    Args:
        task_id: Task identifier.
        graph: Exploration graph.
        assets: Asset graph.
        store: Optional task store for the authorized scope.
        scope: Optional explicit scope override.

    Returns:
        Mapping with ``domains``, ``assets`` rows and ``gaps``.
    """
    scope_items = scope if scope is not None else _scope(store, task_id)
    ledger_rows = _ledger_rows(task_id)
    rows: list[dict[str, Any]] = []
    gap_rows: list[dict[str, Any]] = []
    for asset in _scoped_assets(assets, scope_items, task_id):
        kind = str(getattr(asset, "kind", "") or "")
        value = str(getattr(asset, "value", "") or "")
        wanted = domains_for_kind(kind)
        evidence, outcomes = _tested_domains_for_asset(asset, graph, ledger_rows, task_id)
        cells: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for domain in wanted:
            hits = evidence.get(domain, [])
            tested = bool(hits)
            cells[domain] = {
                "tested": tested,
                "outcome": outcomes.get(domain, "not_examined" if not tested else "observed"),
                "evidence": hits[:5],
            }
            if not tested:
                missing.append(domain)
        row = {
            "asset_id": int(getattr(asset, "asset_id", 0) or 0),
            "kind": kind,
            "value": value[:300],
            "domains": cells,
            "missing": missing,
            "complete": not missing,
        }
        rows.append(row)
        if missing:
            gap_rows.append({"asset_id": row["asset_id"], "kind": kind, "value": row["value"], "missing": missing})
    return {"domains": list(DOMAINS), "host_domains": list(HOST_DOMAINS), "assets": rows, "gaps": gap_rows}


def gaps(task_id: str, graph, assets, store=None, limit: int = 20) -> list[dict[str, Any]]:
    """Return assets with untested problem domains, bounded."""
    return matrix(task_id, graph, assets, store)["gaps"][: max(1, int(limit or 20))]


def render(task_id: str, graph, assets, store=None, top_n: int = 10) -> str:
    """Render a compact planner prompt block with the largest domain gaps."""
    try:
        data = matrix(task_id, graph, assets, store)
    except Exception:
        return ""
    rows = sorted(
        data["gaps"],
        key=lambda row: (-len(row["missing"]), row["asset_id"]),
    )[: max(1, int(top_n or 10))]
    total_assets = len(data["assets"])
    if not total_assets:
        return ""
    if not rows:
        return "\n\n[Problem-domain coverage] every scoped asset has all tracked domains examined"
    lines = [
        f"\n\n[Problem-domain coverage: {len(data['gaps'])} asset(s) with untested domains; next {len(rows)}]",
    ]
    for row in rows:
        lines.append(
            f"- #{row['asset_id']} {row['kind']}:{row['value'][:80]} missing: {', '.join(row['missing'])}"
        )
    return "\n".join(lines)


def overview(task_id: str, graph, assets, store=None) -> dict[str, Any]:
    """Return counts suitable for the operator task view."""
    data = matrix(task_id, graph, assets, store)
    tested = sum(1 for row in data["assets"] for cell in row["domains"].values() if cell["tested"])
    total = sum(len(row["domains"]) for row in data["assets"])
    return {
        **data,
        "summary": {
            "assets": len(data["assets"]),
            "cells_tested": tested,
            "cells_total": total,
            "pct": round(100.0 * tested / total, 1) if total else 0.0,
            "assets_with_gaps": len(data["gaps"]),
        },
    }


__all__ = [
    "DOMAINS",
    "HOST_DOMAINS",
    "domains_for_kind",
    "domains_in_text",
    "gaps",
    "matrix",
    "overview",
    "render",
]
