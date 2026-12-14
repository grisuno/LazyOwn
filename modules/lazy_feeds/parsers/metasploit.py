"""Metasploit parser: Rapid7 module metadata JSON.

Row schema: ``{cve, fullname, title, path, kind, platform, rank, rank_name,
rport, author, date, url, raw_url, arch, targets}`` - one row per
(module, CVE) pair. Metasploit modules are the most reliable runnable stock:
they carry a check() and a payload contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import extract_cve_ids
from modules.lazy_feeds.parsers._common import as_int, clip, load_json, norm_date

NAME = "metasploit"

_REPO = "https://github.com/rapid7/metasploit-framework"
_RAW = "https://raw.githubusercontent.com/rapid7/metasploit-framework/master"

RANK_NAMES: dict[str, int] = {
    "manual": 0,
    "low": 1,
    "average": 2,
    "normal": 3,
    "good": 4,
    "great": 5,
    "excellent": 6,
}


def _rank(value: Any) -> tuple[int, str]:
    """Map a rank name or number to ``(numeric, label)``."""
    if isinstance(value, int):
        return max(0, min(value, 6)), ""
    label = str(value or "").strip()
    return RANK_NAMES.get(label.lower(), 0), label


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse Metasploit module metadata into per-CVE rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        Rows for every module that references at least one CVE.
    """
    rows: list[dict[str, Any]] = []
    for _url, payload in documents:
        doc = load_json(payload)
        if not isinstance(doc, dict):
            continue
        for module in doc.values():
            if not isinstance(module, dict):
                continue
            references = [str(ref) for ref in module.get("references") or [] if str(ref)]
            cves = extract_cve_ids(" ".join(references))
            if not cves:
                continue
            fullname = str(module.get("fullname", "") or "").strip()
            path = str(module.get("path", "") or "").strip()
            rank, rank_name = _rank(module.get("rank"))
            author = ", ".join(str(a) for a in (module.get("author") or [])[:4] if a)
            targets = [str(target.get("name", "")) for target in module.get("targets") or [] if isinstance(target, dict)]
            for cve in cves:
                rows.append(
                    {
                        "cve": cve,
                        "fullname": fullname,
                        "title": clip(module.get("name"), 300),
                        "path": path,
                        "kind": str(module.get("type", "") or "").strip(),
                        "platform": str(module.get("platform", "") or "").strip(),
                        "rank": rank,
                        "rank_name": rank_name,
                        "rport": as_int(module.get("rport"), 0),
                        "author": clip(author, 200),
                        "date": norm_date(module.get("disclosure_date")),
                        "url": f"{_REPO}/blob/master{path}" if path else _REPO,
                        "raw_url": f"{_RAW}{path}" if path else "",
                        "arch": str(module.get("arch", "") or "").strip(),
                        "targets": targets[:10],
                    }
                )
    return rows


__all__ = ["NAME", "RANK_NAMES", "parse"]
