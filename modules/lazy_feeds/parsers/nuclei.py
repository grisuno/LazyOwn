"""Nuclei parser: the nuclei-templates CVE index (JSONL).

Row schema: ``{cve, template, name, severity, cvss, description, path,
url, raw_url}``. Templates are safe detection stock: they fingerprint the
target and confirm exposure without firing an exploit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import normalize_cve
from modules.lazy_feeds.parsers._common import as_float, clip, iter_jsonl

NAME = "nuclei"

_REPO = "https://github.com/projectdiscovery/nuclei-templates"
_RAW = "https://raw.githubusercontent.com/projectdiscovery/nuclei-templates/main"


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse the nuclei CVE index into per-template rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        One row per CVE-named template.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _url, payload in documents:
        for item in iter_jsonl(payload):
            if not isinstance(item, dict):
                continue
            cve = normalize_cve(str(item.get("ID", "")))
            if not cve or cve in seen:
                continue
            seen.add(cve)
            info_raw = item.get("Info")
            info = info_raw if isinstance(info_raw, dict) else {}
            classification_raw = info.get("Classification")
            classification = classification_raw if isinstance(classification_raw, dict) else {}
            path = str(item.get("file_path", "") or "").strip()
            rows.append(
                {
                    "cve": cve,
                    "template": cve,
                    "name": clip(info.get("Name"), 300),
                    "severity": str(info.get("Severity", "") or "").strip().lower(),
                    "cvss": as_float(classification.get("CVSSScore")),
                    "description": clip(info.get("Description"), 2000),
                    "path": path,
                    "url": f"{_REPO}/blob/main/{path}" if path else _REPO,
                    "raw_url": f"{_RAW}/{path}" if path else "",
                }
            )
    return rows


__all__ = ["NAME", "parse"]
