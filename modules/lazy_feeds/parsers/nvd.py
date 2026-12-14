"""NVD parser: NIST NVD 2.0 JSON feeds (yearly, modified and recent).

Row schema::

    {cve, description, published, modified, status, cvss, cvss_vector,
     severity, cwes, products: [{vendor, product, ranges: [{criteria,
     version, start_including, start_excluding, end_including,
     end_excluding}]}], refs}

The ``products`` ranges are what makes "which vulnerabilities affect PHP
8.1.2" answerable: NVD describes affected software as CPE matches, either
an exact version or a wildcard with explicit bounds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from modules.lazy_feeds.parsers._common import as_float, clip, load_json, norm_date

NAME = "nvd"

MAX_PRODUCTS = 40
MAX_RANGES = 60
MAX_REFS = 20

_METRIC_KEYS = ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2")


def split_cpe(criteria: str) -> list[str]:
    """Split a CPE 2.3 string on unescaped colons.

    Args:
        criteria: ``cpe:2.3:a:vendor:product:version:...``.

    Returns:
        Components with backslash escapes removed.
    """
    parts: list[str] = []
    current: list[str] = []
    escaped = False
    for char in str(criteria or ""):
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def _best_metric(metrics: Mapping[str, Any]) -> tuple[float, str, str]:
    """Return the highest CVSS ``(score, vector, severity)`` available."""
    best = (0.0, "", "")
    for key in _METRIC_KEYS:
        for metric in metrics.get(key) or []:
            if not isinstance(metric, dict):
                continue
            data_raw = metric.get("cvssData")
            data = data_raw if isinstance(data_raw, dict) else {}
            score = as_float(data.get("baseScore"), 0.0)
            if score > best[0]:
                best = (
                    score,
                    str(data.get("vectorString", "") or ""),
                    str(data.get("baseSeverity", "") or metric.get("baseSeverity", "") or "").lower(),
                )
    return best


def _products(configurations: Any) -> list[dict[str, Any]]:
    """Collect CPE product/version ranges from NVD configurations."""
    merged: dict[tuple[str, str], list[dict[str, Any]]] = {}
    nodes: list[Any] = []
    for config in configurations or []:
        if isinstance(config, dict):
            nodes.extend(config.get("nodes") or [])
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for match in node.get("cpeMatch") or []:
            if not isinstance(match, dict) or not match.get("vulnerable", True):
                continue
            parts = split_cpe(str(match.get("criteria", "")))
            if len(parts) < 6:
                continue
            vendor, product, version = parts[3], parts[4], parts[5]
            if not product or product in ("*", "-"):
                continue
            row = {
                "criteria": str(match.get("criteria", "")),
                "version": version,
                "start_including": str(match.get("versionStartIncluding", "") or ""),
                "start_excluding": str(match.get("versionStartExcluding", "") or ""),
                "end_including": str(match.get("versionEndIncluding", "") or ""),
                "end_excluding": str(match.get("versionEndExcluding", "") or ""),
            }
            bucket = merged.setdefault((vendor, product), [])
            if row not in bucket and len(bucket) < MAX_RANGES:
                bucket.append(row)
    out = [
        {"vendor": vendor, "product": product, "ranges": ranges}
        for (vendor, product), ranges in list(merged.items())[:MAX_PRODUCTS]
    ]
    return out


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse NVD feed documents into CVE rows.

    Args:
        documents: ``(url, payload)`` pairs (payloads are gzipped JSON).
        params: Feed parameters (unused).

    Returns:
        One row per CVE; malformed documents are skipped whole.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _url, payload in documents:
        doc = load_json(payload)
        if not isinstance(doc, dict):
            continue
        for item in doc.get("vulnerabilities") or []:
            cve = item.get("cve") if isinstance(item, dict) else None
            if not isinstance(cve, dict):
                continue
            cve_id = str(cve.get("id", "") or "").strip().upper()
            if not cve_id.startswith("CVE-") or cve_id in seen:
                continue
            seen.add(cve_id)
            descriptions = cve.get("descriptions") or []
            description = next(
                (
                    str(d.get("value", ""))
                    for d in descriptions
                    if isinstance(d, dict) and str(d.get("lang", "")).startswith("en")
                ),
                "",
            )
            cwes: list[str] = []
            for weakness in cve.get("weaknesses") or []:
                for entry in (weakness or {}).get("description") or []:
                    value = str((entry or {}).get("value", "")).strip().upper()
                    if value.startswith("CWE-") and value not in cwes:
                        cwes.append(value)
            score, vector, severity = _best_metric(cve.get("metrics") or {})
            refs: list[str] = []
            for ref in cve.get("references") or []:
                url = str((ref or {}).get("url", "") or "").strip()
                if url and url not in refs:
                    refs.append(url)
            rows.append(
                {
                    "cve": cve_id,
                    "description": clip(description),
                    "published": norm_date(cve.get("published")),
                    "modified": norm_date(cve.get("lastModified")),
                    "status": str(cve.get("vulnStatus", "") or "").strip(),
                    "cvss": score,
                    "cvss_vector": vector,
                    "severity": severity,
                    "cwes": cwes,
                    "products": _products(cve.get("configurations")),
                    "refs": refs[:MAX_REFS],
                }
            )
    return rows


__all__ = ["MAX_PRODUCTS", "NAME", "parse", "split_cpe"]
