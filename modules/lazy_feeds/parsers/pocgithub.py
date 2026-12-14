"""PoC-in-GitHub parser: the nomi-sec README index.

The upstream README lists, per CVE, one bullet per proof-of-concept
repository::

    ### CVE-2026-0006 (2026-03-02)
    - [owner/repo](https://github.com/owner/repo)

Row schema: ``{cve, repo, url, author, cve_date}``. PoC repositories are
review stock: an operator or agent reads and adapts them before running.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import is_cve_id, normalize_cve
from modules.lazy_feeds.parsers._common import text

NAME = "pocgithub"

_ALLOWED_PREFIX = "https://github.com/"
MAX_ROWS = 500_000


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse the PoC-in-GitHub README into repository rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        Rows bounded by :data:`MAX_ROWS`.
    """
    rows: list[dict[str, Any]] = []
    current = ""
    current_date = ""
    for _url, payload in documents:
        for line in text(payload).splitlines():
            if line.startswith("### "):
                parts = line[4:].split()
                candidate = normalize_cve(parts[0]) if parts else ""
                current = candidate if is_cve_id(candidate) else ""
                current_date = parts[1].strip("()") if len(parts) > 1 else ""
                continue
            if not current or not line.startswith("- ["):
                continue
            rest = line[3:]
            if "](" not in rest:
                continue
            repo, _, tail = rest.partition("](")
            url = tail.rstrip(")").strip()
            if not url.startswith(_ALLOWED_PREFIX):
                continue
            rows.append(
                {
                    "cve": current,
                    "repo": repo.strip(),
                    "url": url,
                    "author": repo.split("/")[0].strip(),
                    "cve_date": current_date,
                }
            )
            if len(rows) >= MAX_ROWS:
                return rows
    return rows


__all__ = ["MAX_ROWS", "NAME", "parse"]
