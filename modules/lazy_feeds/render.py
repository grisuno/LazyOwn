"""Plain-text rendering of feed engine results.

Pure string builders, one per report, so the CLI prints and the MCP/agent
surfaces reuse the same output without duplicating formatting logic.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_LINE = "-" * 72


def _section(title: str, lines: Sequence[str]) -> list[str]:
    """Build one titled section, dropping empty lines."""
    body = [line for line in lines if str(line).strip()]
    if not body:
        return []
    return [f"[{title}]", *body, ""]


def render_sync(results: Sequence[Any]) -> str:
    """Render sync results.

    Args:
        results: :class:`modules.lazy_feeds.sync.SyncResult` objects.

    Returns:
        One line per feed plus warnings.
    """
    lines: list[str] = []
    for result in results:
        state = "ok" if getattr(result, "ok", False) else "skip"
        rows = getattr(result, "rows", 0)
        name = getattr(result, "name", "")
        lines.append(f"{state:4} {name:<14} {rows:>8} rows")
        for warning in getattr(result, "warnings", []) or []:
            lines.append(f"     ! {warning}")
    return "\n".join(lines)


def render_stock(rows: Sequence[Mapping[str, Any]]) -> str:
    """Render stock summaries.

    Args:
        rows: Rows from :func:`modules.lazy_feeds.stock.stock_rows`.

    Returns:
        Aligned table text.
    """
    if not rows:
        return "no stock rows (sync exploitdb/metasploit/nuclei/pocgithub/vulhub first)"
    lines = [f"{'source':<11}{'conf':>5}  {'run':<4}{'cve':<16} id"]
    for row in rows:
        lines.append(
            f"{str(row.get('source', '')):<11}{float(row.get('confidence', 0)):>5.2f}  "
            f"{'yes' if row.get('runnable') else 'no':<4}"
            f"{str(row.get('cve', '') or '-'):<16} {row.get('id', '')}"
        )
    return "\n".join(lines)


def render_intel(intel: Mapping[str, Any]) -> str:
    """Render one CVE intelligence record.

    Args:
        intel: Record from :func:`modules.lazy_feeds.intel.cve_intel`.

    Returns:
        Multi-section text.
    """
    if intel.get("error"):
        return f"error: {intel['error']}"
    cve = intel.get("cve", "")
    lines: list[str] = [f"{cve}  heat={intel.get('heat', '')}"]
    title = str(intel.get("title", "") or "")
    if title:
        lines.extend(["", title[:600]])
    kev = intel.get("kev") or {}
    epss = intel.get("epss") or {}
    nvd = intel.get("nvd") or {}
    evidence = [
        f"CISA KEV      : {'yes' if kev else 'no'}"
        + (f"  added {kev.get('date_added', '')}  due {kev.get('due', '')}  ransomware {kev.get('ransomware', '')}" if kev else ""),
        f"EPSS          : {float(epss.get('epss', 0.0)):.4f}  (pct {float(epss.get('percentile', 0.0)):.2f})" if epss else "EPSS          : unknown",
        f"CVSS          : {float(nvd.get('cvss') or 0.0):.1f} {nvd.get('severity', '')}".rstrip(),
        f"CWE           : {', '.join(intel.get('cwes') or []) or '-'}",
    ]
    lines.extend(_section("evidence", evidence))
    exploit_lines: list[str] = []
    for source, rows in (intel.get("exploits") or {}).items():
        if rows:
            exploit_lines.append(f"{source:<12}: {len(rows)} entr{'y' if len(rows) == 1 else 'ies'}")
    stock_ids = list(intel.get("stock_ids") or [])
    if stock_ids:
        exploit_lines.append(f"stock        : {', '.join(stock_ids[:6])}")
    lines.extend(_section("exploits", exploit_lines))
    explanation: list[str] = []
    for cwe in (intel.get("cwe_details") or [])[:3]:
        name = cwe.get("name", "")
        description = str(cwe.get("description", "") or "")[:400]
        explanation.append(f"CWE-{cwe.get('id')} {name}: {description}")
    for pattern in (intel.get("capec") or [])[:3]:
        explanation.append(f"CAPEC-{pattern.get('id')} {pattern.get('name', '')}")
    techniques = list(intel.get("techniques") or [])
    if techniques:
        explanation.append(f"ATT&CK        : {', '.join(techniques[:12])}")
    lines.extend(_section("explanation", explanation))
    lab_lines = [f"{row.get('path', '')}: {row.get('url', '')}" for row in (intel.get("labs") or [])[:4]]
    lines.extend(_section("labs", lab_lines))
    from modules.lazy_feeds.playbook import commands_for_intel

    lines.extend(_section("next commands", commands_for_intel(intel)))
    return "\n".join(lines)


def render_explain(record: Mapping[str, Any]) -> str:
    """Render one CWE explanation.

    Args:
        record: Result from :func:`modules.lazy_feeds.intel.explain`.

    Returns:
        Multi-section text.
    """
    cwe = record.get("cwe")
    if not cwe:
        return "unknown CWE"
    lines = [f"CWE-{cwe.get('id')}  {cwe.get('name', '')}  ({cwe.get('abstraction', '')})"]
    if cwe.get("description"):
        lines.extend(["", str(cwe["description"])[:1200]])
    consequences = [
        (str(item.get("impact", "")) if isinstance(item, Mapping) else str(item))[:200]
        for item in (cwe.get("consequences") or [])
    ]
    lines.extend(_section("consequences", consequences[:6]))
    mitigations = [
        f"{item.get('phase', '')}: {item.get('description', '')}"[:400]
        for item in (cwe.get("mitigations") or [])
        if isinstance(item, Mapping)
    ]
    lines.extend(_section("mitigations", mitigations[:6]))
    detection = [
        f"{item.get('method', '')}: {item.get('description', '')}"[:400]
        for item in (cwe.get("detection") or [])
        if isinstance(item, Mapping)
    ]
    lines.extend(_section("detection", detection[:4]))
    patterns = [f"CAPEC-{row.get('id')} {row.get('name', '')}" for row in (record.get("capec") or [])[:6]]
    lines.extend(_section("attack patterns", patterns))
    techniques = list(record.get("techniques") or [])
    if techniques:
        lines.extend(_section("att&ck", [", ".join(techniques[:12])]))
    lines.extend(_section("next commands", list(record.get("commands") or [])))
    return "\n".join(lines)


def render_technique(record: Mapping[str, Any]) -> str:
    """Render one ATT&CK technique.

    Args:
        record: Result from :func:`modules.lazy_feeds.intel.technique`.

    Returns:
        Multi-section text.
    """
    rows = record.get("rows") or []
    if not rows:
        return f"unknown technique {record.get('id', '')}"
    first = rows[0]
    lines = [f"{first.get('id')}  {first.get('name', '')}  [{first.get('domain', '')}]"]
    if first.get("tactics"):
        lines.append(f"tactics: {', '.join(first['tactics'])}")
    if first.get("platforms"):
        lines.append(f"platforms: {', '.join(first['platforms'])}")
    if first.get("description"):
        lines.extend(["", str(first["description"])[:1200]])
    if first.get("detection"):
        lines.extend(_section("detection", [str(first["detection"])[:800]]))
    mitigations = [
        f"{item.get('id', '')} {item.get('name', '')}: {item.get('description', '')}"[:400]
        for item in record.get("mitigations") or []
    ]
    lines.extend(_section("mitigations", mitigations[:6]))
    patterns = [f"CAPEC-{row.get('id')} {row.get('name', '')}" for row in (record.get("capec") or [])[:6]]
    lines.extend(_section("capec", patterns))
    if first.get("url"):
        lines.append(str(first["url"]))
    return "\n".join(lines)


def render_versions(rows: Sequence[Mapping[str, Any]], product: str, version: str) -> str:
    """Render product-version matches.

    Args:
        rows: Rows from :func:`modules.lazy_feeds.intel.versions`.
        product: Queried product.
        version: Queried version ('' for all).

    Returns:
        Aligned table text.
    """
    header = f"{product} {version}".strip()
    if not rows:
        return f"no vulnerabilities found for {header} (sync nvd/osv/kev first)"
    lines = [f"{len(rows)} candidate(s) for {header}:", f"{'heat':<6}{'cvss':>5}  {'cve':<16}{'source':<8}"]
    for row in rows:
        lines.append(
            f"{str(row.get('heat', '')):<6}{float(row.get('cvss') or 0):>5.1f}  "
            f"{str(row.get('cve', '')):<16}{str(row.get('source', '')):<8}"
        )
    return "\n".join(lines)


__all__ = [
    "render_explain",
    "render_intel",
    "render_stock",
    "render_sync",
    "render_technique",
    "render_versions",
]
