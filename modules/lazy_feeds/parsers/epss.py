"""FIRST EPSS parser: daily exploit-prediction scores CSV (gzipped).

Row schema: ``{cve, epss, percentile}``. ``epss`` is the probability
(0..1) that the CVE is exploited in the next 30 days and ``percentile``
its rank against every scored CVE.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import normalize_cve
from modules.lazy_feeds.parsers._common import gunzip_if_needed, text

NAME = "epss"


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse EPSS CSV documents into score rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        Rows ``{cve, epss, percentile}`` for every valid line.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _url, payload in documents:
        body = text(gunzip_if_needed(payload))
        reader = csv.DictReader(io.StringIO("\n".join(line for line in body.splitlines() if not line.startswith("#"))))
        for item in reader:
            cve = normalize_cve(str(item.get("cve", "")))
            if not cve or cve in seen:
                continue
            try:
                score = float(item.get("epss", ""))
                percentile = float(item.get("percentile", ""))
            except (TypeError, ValueError):
                continue
            seen.add(cve)
            rows.append({"cve": cve, "epss": score, "percentile": percentile})
    return rows


__all__ = ["NAME", "parse"]
