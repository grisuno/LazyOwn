"""Vulhub parser: the repository tree of reproducible docker labs.

Each two-level path ``<app>/<vulnerability-dir>`` whose directory name
carries a CVE id becomes a practice lab. Row schema: ``{cve, app, path,
url, readme_url}``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import extract_cve_ids
from modules.lazy_feeds.parsers._common import load_json

NAME = "vulhub"

_REPO = "https://github.com/vulhub/vulhub"
_RAW = "https://raw.githubusercontent.com/vulhub/vulhub/master"


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse the Vulhub tree listing into lab rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        One row per (CVE, lab directory).
    """
    rows: list[dict[str, Any]] = []
    for _url, payload in documents:
        doc = load_json(payload)
        if not isinstance(doc, dict):
            continue
        tree = [item for item in doc.get("tree") or [] if isinstance(item, dict)]
        paths = {str(item.get("path", "")) for item in tree if item.get("type") == "blob"}
        for item in tree:
            if item.get("type") != "tree":
                continue
            path = str(item.get("path", "") or "")
            parts = path.split("/")
            if len(parts) != 2:
                continue
            readme = f"{path}/README.md"
            for cve in extract_cve_ids(parts[1]):
                rows.append(
                    {
                        "cve": cve,
                        "app": parts[0],
                        "path": path,
                        "url": f"{_REPO}/tree/master/{path}",
                        "readme_url": f"{_RAW}/{readme}" if readme in paths else "",
                    }
                )
    return rows


__all__ = ["NAME", "parse"]
