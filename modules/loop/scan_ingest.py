"""Unified scan-ingest parser for nmap, httpx, nuclei and bbot output.

Pure normalization layer: it turns raw scan artifacts into flat asset/fact/
finding rows without touching the graph, making the same rows reusable by the
CLI, world model and tests. Nmap XML reuses the canonical parser in
:mod:`modules.nmap_fingerprint`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

FORMATS = ("auto", "nmap", "httpx", "nuclei", "bbot")
_HOST_RE = re.compile(r"(?i)^[a-z0-9][a-z0-9._-]{1,252}$|^\d{1,3}(?:\.\d{1,3}){3}$")


def detect_format(path: str | Path, text: str = "") -> str:
    """Return the best matching format from the file suffix or content."""
    suffix = Path(str(path)).suffix.lower()
    if suffix in (".xml",) or "<nmaprun" in text[:500].lower():
        return "nmap"
    if suffix in (".jsonl", ".ndjson") or text.lstrip().startswith("{"):
        head = text.lstrip()[:4000].lower()
        if "\"template-id\"" in head or "\"template_id\"" in head or "nuclei" in str(path).lower():
            return "nuclei"
        if "\"event_type\"" in head or "\"bbot\"" in head:
            return "bbot"
        if "\"url\"" in head or "\"status_code\"" in head or "httpx" in str(path).lower():
            return "httpx"
        return "bbot"
    return "httpx"


def _host_from_url(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _asset(kind: str, value: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"kind": kind, "value": str(value)[:300], "meta": dict(meta or {})}


def _fact(text: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"text": str(text)[:600], "meta": dict(meta or {})}


def _finding(text: str, severity: str = "medium", meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"text": str(text)[:600], "severity": str(severity or "medium")[:20], "meta": dict(meta or {})}


def _dedupe(rows: list[dict[str, Any]], key: str = "value") -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        value = str(row.get(key, "") or "")
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(row)
    return out


def _parse_nmap(text: str, target: str = "") -> dict[str, Any]:
    from modules.nmap_fingerprint import parse_nmap_xml_text

    services = parse_nmap_xml_text(text)
    assets: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    for svc in services:
        label = svc.display_name or svc.name or f"{svc.port}/{svc.protocol}"
        port_value = f"{target}:{svc.port}" if target else f"port:{svc.port}"
        assets.append(
            _asset(
                "service",
                port_value,
                {"port": svc.port, "protocol": svc.protocol, "name": svc.name, "product": svc.product, "version": svc.version},
            )
        )
        facts.append(
            _fact(
                f"{svc.port}/{svc.protocol} {label}",
                {"port": svc.port, "service": svc.name, "version": svc.version, "source": "nmap"},
            )
        )
    return {"format": "nmap", "assets": _dedupe(assets), "facts": _dedupe(facts, "text"), "findings": [], "services": [vars(s) for s in services]}


def _parse_httpx(rows: list[dict[str, Any]], target: str = "") -> dict[str, Any]:
    assets: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for row in rows:
        url = str(row.get("url") or row.get("input") or row.get("host") or "").strip()
        host = str(row.get("host") or _host_from_url(url) or target).strip()
        if url:
            assets.append(_asset("url", url, {"status_code": row.get("status_code"), "title": str(row.get("title", "") or "")[:120]}))
            if host:
                assets.append(_asset("host", host, {"source": "httpx"}))
            facts.append(
                _fact(
                    f"{url} -> {row.get('status_code', '')} {row.get('title', '')}".strip(),
                    {"source": "httpx", "technologies": row.get("tech") or row.get("technologies") or []},
                )
            )
            cve = str(row.get("cve", "") or "")
            if cve:
                findings.append(_finding(f"{url} exposes {cve}", "medium", {"cve": cve, "source": "httpx"}))
    return {"format": "httpx", "assets": _dedupe(assets), "facts": _dedupe(facts, "text"), "findings": _dedupe(findings, "text"), "services": []}


def _parse_nuclei(rows: list[dict[str, Any]], target: str = "") -> dict[str, Any]:
    assets: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for row in rows:
        info = row.get("info") if isinstance(row.get("info"), dict) else {}
        template = str(row.get("template-id") or row.get("template_id") or row.get("template") or "nuclei").strip()
        matched = str(row.get("matched-at") or row.get("matched_at") or row.get("host") or row.get("url") or "").strip()
        name = str(info.get("name") or template)
        severity = str(info.get("severity") or row.get("severity") or "medium").lower()
        if not matched and not template:
            continue
        if matched:
            assets.append(_asset("url" if "://" in matched else "host", matched))
            host = _host_from_url(matched) or (matched if "://" not in matched else "")
            if host:
                assets.append(_asset("host", host or target))
        tags = info.get("tags") if isinstance(info.get("tags"), (list, tuple)) else []
        classification = info.get("classification") if isinstance(info.get("classification"), dict) else {}
        cve = classification.get("cve-id") or row.get("cve-id") or row.get("cve")
        if isinstance(cve, list):
            cve = cve[0] if cve else ""
        findings.append(
            _finding(
                f"{name} [{template}] at {matched or target}",
                severity,
                {"template_id": template, "matched_at": matched, "tags": list(tags), "cve": str(cve or "")},
            )
        )
        facts.append(
            _fact(
                f"nuclei {template} matched {matched or target}",
                {"source": "nuclei", "severity": severity, "template_id": template},
            )
        )
    return {"format": "nuclei", "assets": _dedupe(assets), "facts": _dedupe(facts, "text"), "findings": _dedupe(findings, "text"), "services": []}


def _parse_bbot(rows: list[dict[str, Any]], target: str = "") -> dict[str, Any]:
    assets: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for row in rows:
        event_type = str(row.get("event_type") or row.get("type") or "").strip().lower()
        data = str(row.get("data") or row.get("host") or row.get("url") or row.get("dns_name") or row.get("ip") or "").strip()
        if not data:
            continue
        if "url" in event_type:
            assets.append(_asset("url", data))
            host = _host_from_url(data)
            if host:
                assets.append(_asset("host", host))
        elif "dns" in event_type or "host" in event_type or _HOST_RE.match(data):
            assets.append(_asset("host", data.split("/")[0].split(":")[0]))
        elif "finding" in event_type or "vuln" in event_type:
            sev = str(row.get("severity") or "medium").lower()
            findings.append(_finding(str(row.get("description") or data), sev, {"source": "bbot", "event_type": event_type}))
        facts.append(_fact(f"bbot {event_type or 'event'}: {data}", {"source": "bbot", "event_type": event_type}))
    if not assets and target:
        assets.append(_asset("host", target))
    return {"format": "bbot", "assets": _dedupe(assets), "facts": _dedupe(facts, "text"), "findings": _dedupe(findings, "text"), "services": []}


def _json_rows(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    stripped = str(text or "").strip()
    if not stripped:
        return rows
    if stripped.startswith("["):
        try:
            data = json.loads(stripped)
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        except json.JSONDecodeError:
            return rows
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def parse_text(text: str, format_name: str = "auto", target: str = "", path: str = "") -> dict[str, Any]:
    """Parse scan output text into normalized asset/fact/finding rows.

    Args:
        text: Raw scan document.
        format_name: ``auto``, ``nmap``, ``httpx``, ``nuclei`` or ``bbot``.
        target: Optional target host added to derived facts.
        path: Original filename used for auto-detection.

    Returns:
        Mapping with ``format``, ``assets``, ``facts``, ``findings`` and
        ``services`` rows.
    """
    fmt = str(format_name or "auto").strip().lower()
    if fmt not in FORMATS:
        raise ValueError(f"unsupported scan format: {format_name}")
    if fmt == "auto":
        fmt = detect_format(path, text)
    if fmt == "nmap":
        return _parse_nmap(text, target=target)
    rows = _json_rows(text)
    if fmt == "nuclei":
        return _parse_nuclei(rows, target=target)
    if fmt == "bbot":
        return _parse_bbot(rows, target=target)
    return _parse_httpx(rows, target=target)


def parse_file(path: str | Path, format_name: str = "auto", target: str = "") -> dict[str, Any]:
    """Read one scan artifact from disk and parse it."""
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8", errors="replace")
    return parse_text(text, format_name=format_name, target=target, path=str(file_path))


def apply_to_task(task_id: str, result: dict[str, Any], *, source: str = "scan_ingest") -> dict[str, int]:
    """Persist parsed rows into the loop asset/exploration graph of one task.

    Args:
        task_id: Owning loop task id.
        result: Output from :func:`parse_text` or :func:`parse_file`.
        source: Provenance label stored on created facts/findings.

    Returns:
        Counts of inserted assets, facts and findings.
    """
    from modules.lazy_loop import AssetGraph, ExplorationGraph
    from modules.loop import coverage_ledger, paths

    del paths
    assets = AssetGraph()
    graph = ExplorationGraph(str(task_id))
    counts = {"assets": 0, "facts": 0, "findings": 0}
    for row in result.get("assets", []) or []:
        try:
            assets.insert(str(row.get("kind", "host")), str(row.get("value", "")), task_id=str(task_id))
            counts["assets"] += 1
        except Exception:
            continue
    existing_facts = {node.text for node in graph.list("fact")}
    for row in result.get("facts", []) or []:
        text = str(row.get("text", "") or "").strip()
        if not text or text in existing_facts:
            continue
        meta = dict(row.get("meta") or {})
        meta.setdefault("source", source)
        graph.add_node("fact", text[:600], state="done", meta=meta)
        existing_facts.add(text)
        counts["facts"] += 1
    for row in result.get("findings", []) or []:
        text = str(row.get("text", "") or "").strip()
        if not text:
            continue
        graph.add_node(
            "finding",
            text[:600],
            state="pending",
            meta={
                **dict(row.get("meta") or {}),
                "severity": str(row.get("severity", "medium") or "medium"),
                "status": "pending",
                "source": source,
            },
        )
        counts["findings"] += 1
    if counts["assets"] or counts["facts"]:
        try:
            coverage_ledger.record(
                str(task_id),
                source,
                "recon",
                "no_issue_found" if not counts["findings"] else "reported",
                evidence=f"{counts['assets']} assets, {counts['facts']} facts",
                reason="scan ingest",
            )
        except Exception:
            pass
    return counts


__all__ = ["FORMATS", "apply_to_task", "detect_format", "parse_file", "parse_text"]
