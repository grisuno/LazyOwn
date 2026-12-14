"""CISA KEV parser: Known Exploited Vulnerabilities JSON.

Row schema: ``{cve, vendor, product, name, date_added, due, action,
ransomware, notes}``. The catalog is the authoritative in-the-wild signal:
being listed means exploitation was confirmed, not predicted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import normalize_cve
from modules.lazy_feeds.parsers._common import clip, load_json, norm_date

NAME = "kev"


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse every KEV document into vulnerability intel rows.

    Args:
        documents: ``(url, payload)`` pairs fetched for this feed.
        params: Feed parameters (unused).

    Returns:
        Deduplicated rows keyed by CVE id.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _url, payload in documents:
        doc = load_json(payload)
        if not isinstance(doc, dict):
            continue
        for item in doc.get("vulnerabilities") or []:
            if not isinstance(item, dict):
                continue
            cve = normalize_cve(str(item.get("cveID", "")))
            if not cve or cve in seen:
                continue
            seen.add(cve)
            rows.append(
                {
                    "cve": cve,
                    "vendor": clip(item.get("vendorProject"), 120),
                    "product": clip(item.get("product"), 120),
                    "name": clip(item.get("vulnerabilityName"), 300),
                    "date_added": norm_date(item.get("dateAdded")),
                    "due": norm_date(item.get("dueDate")),
                    "action": clip(item.get("requiredAction"), 1000),
                    "ransomware": str(item.get("knownRansomwareCampaignUse", "") or "").strip(),
                    "notes": clip(item.get("notes"), 1000),
                }
            )
    return rows


__all__ = ["NAME", "parse"]
