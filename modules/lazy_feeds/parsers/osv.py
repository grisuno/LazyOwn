"""OSV parser: OSV.dev bulk exports per ecosystem (``all.zip``).

Every zip member is one advisory JSON. Row schema::

    {id, cves, aliases, summary, details, severity: [{type, score}],
     published, modified, affected: [{package, ecosystem, ranges,
     versions_count}]}

OSV adds what NVD lacks: the concrete package plus the ranges where the
bug exists and the version that fixes it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import extract_cve_ids
from modules.lazy_feeds.parsers._common import clip, zip_members

NAME = "osv"

MAX_AFFECTED = 20
MAX_RANGES = 10
MAX_ROWS = 400_000


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse OSV ecosystem archives into advisory rows.

    Args:
        documents: ``(url, payload)`` pairs of ``all.zip`` archives.
        params: Feed parameters (unused).

    Returns:
        Deduplicated advisory rows bounded by :data:`MAX_ROWS`.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _url, payload in documents:
        for _member, blob in zip_members(payload, suffix=".json"):
            if len(rows) >= MAX_ROWS:
                return rows
            try:
                import json

                advisory = json.loads(blob.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(advisory, dict):
                continue
            advisory_id = str(advisory.get("id", "") or "").strip()
            if not advisory_id or advisory_id in seen:
                continue
            seen.add(advisory_id)
            aliases = [str(alias) for alias in advisory.get("aliases") or [] if alias]
            cves = extract_cve_ids(" ".join([advisory_id, *aliases]))
            affected_rows: list[dict[str, Any]] = []
            for affected in advisory.get("affected") or []:
                if not isinstance(affected, dict):
                    continue
                package_raw = affected.get("package")
                package = package_raw if isinstance(package_raw, dict) else {}
                ranges = [
                    {"type": str(rng.get("type", "")), "events": rng.get("events") or []}
                    for rng in (affected.get("ranges") or [])[:MAX_RANGES]
                    if isinstance(rng, dict)
                ]
                affected_rows.append(
                    {
                        "package": str(package.get("name", "")),
                        "ecosystem": str(package.get("ecosystem", "")),
                        "ranges": ranges,
                        "versions_count": len(affected.get("versions") or []),
                    }
                )
                if len(affected_rows) >= MAX_AFFECTED:
                    break
            severity = [
                {"type": str(sev.get("type", "")), "score": str(sev.get("score", ""))}
                for sev in advisory.get("severity") or []
                if isinstance(sev, dict)
            ]
            rows.append(
                {
                    "id": advisory_id,
                    "cves": cves,
                    "aliases": aliases,
                    "summary": clip(advisory.get("summary"), 300),
                    "details": clip(advisory.get("details"), 4000),
                    "severity": severity,
                    "published": str(advisory.get("published", "") or ""),
                    "modified": str(advisory.get("modified", "") or ""),
                    "affected": affected_rows,
                }
            )
    return rows


__all__ = ["MAX_ROWS", "NAME", "parse"]
