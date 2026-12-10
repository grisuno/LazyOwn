"""Isolated network graph built from recorded flow telemetry.

The live world model is never touched: flows from the local reference
corpus become their own :class:`NetworkGraph`, whose centrality ranking
feeds crown-jewel priors and a diff against the engagement graph.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import save_json
from modules.world_model import NetworkGraph, NetworkRelation

RELATION_CONNECTS = "connects_to"
_MAX_ROWS = 2_000_000
_HEADER_PROBE_BYTES = 400
_MAX_HOST_CHARS = 120


def _normalise_host(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text[:_MAX_HOST_CHARS]


def _iter_lines(path: Path | str):
    """Yield decoded lines from a text file without loading it whole."""
    try:
        with Path(path).open("r", encoding="utf-8", errors="ignore") as handle:
            yield from handle
    except OSError:
        return


def read_flow_rows(path: Path | str) -> list[dict[str, Any]]:
    """Read flow rows from a JSONL file.

    Expected keys: ``src``, ``dst``, optional ``port``, ``proto``,
    ``bytes`` and ``ts``. The file is streamed so a large capture never
    loads whole into memory; at most :data:`_MAX_ROWS` rows are read.

    Args:
        path: JSONL source.

    Returns:
        Parsed mappings, capped.
    """
    rows: list[dict[str, Any]] = []
    for line in _iter_lines(path):
        if len(rows) >= _MAX_ROWS:
            break
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            rows.append(data)
    return rows


def read_zeek_conn(path: Path | str) -> list[dict[str, Any]]:
    """Read a Zeek ``conn.log`` TSV into flow mappings.

    Args:
        path: Zeek conn log.

    Returns:
        Rows with ``src``, ``dst``, ``port``, ``proto``, ``bytes`` and
        ``ts``; malformed lines are skipped.
    """
    rows: list[dict[str, Any]] = []
    fields: list[str] = []
    for line in _iter_lines(path):
        if len(rows) >= _MAX_ROWS:
            break
        if line.startswith("#fields"):
            fields = line.rstrip("\n").split("\t")[1:]
            continue
        if line.startswith("#") or not line.strip():
            continue
        if not fields:
            continue
        parts = line.rstrip("\n").split("\t")
        if len(parts) < len(fields):
            continue
        row = dict(zip(fields, parts, strict=False))
        try:
            traffic = float(row.get("orig_bytes") or 0) + float(row.get("resp_bytes") or 0)
        except ValueError:
            traffic = 0.0
        rows.append(
            {
                "ts": row.get("ts", ""),
                "src": row.get("id.orig_h", ""),
                "dst": row.get("id.resp_h", ""),
                "port": row.get("id.resp_p", ""),
                "proto": row.get("proto", ""),
                "bytes": traffic,
            }
        )
    return rows


def read_flows(path: Path | str) -> list[dict[str, Any]]:
    """Read flows from a Zeek conn log or a JSONL file.

    Args:
        path: Source file.

    Returns:
        Flow mappings.
    """
    source = Path(path)
    try:
        with source.open("r", encoding="utf-8", errors="ignore") as handle:
            head = handle.read(_HEADER_PROBE_BYTES)
    except OSError:
        return []
    first = next((line for line in head.splitlines() if line.strip()), "")
    if first.lstrip().startswith("{"):
        return read_flow_rows(source)
    if "#fields" in head or head.lstrip().startswith("#separator"):
        return read_zeek_conn(source)
    return read_flow_rows(source)


def build_graph(rows: Iterable[Mapping[str, Any]], salt: str = "") -> NetworkGraph:
    """Build a directed graph from flow rows.

    Args:
        rows: Flow mappings.
        salt: When non-empty, hosts are pseudonymised with it.

    Returns:
        A standalone graph; the world model is not involved.
    """
    from modules.reference_corpus import pseudonymize

    graph = NetworkGraph()
    for row in rows:
        source = _normalise_host(row.get("src", row.get("id.orig_h")))
        target = _normalise_host(row.get("dst", row.get("id.resp_h")))
        if not source or not target or source == target:
            continue
        if salt:
            source = pseudonymize(source, salt)
            target = pseudonymize(target, salt)
        raw_bytes = row.get("bytes")
        if raw_bytes is None:
            try:
                raw_bytes = float(row.get("orig_bytes", 0) or 0) + float(row.get("resp_bytes", 0) or 0)
            except (TypeError, ValueError):
                raw_bytes = 1.0
        try:
            weight = float(raw_bytes or 1.0)
        except (TypeError, ValueError):
            weight = 1.0
        graph.add_relation(
            NetworkRelation(
                source=f"host:{source}",
                target=f"host:{target}",
                relation=RELATION_CONNECTS,
                weight=max(0.0, weight),
                attributes={
                    "port": str(row.get("port", row.get("id.resp_p", "")) or ""),
                    "proto": str(row.get("proto", "") or ""),
                },
            )
        )
    return graph


def centrality_ranking(graph: NetworkGraph, top_k: int = 10) -> list[dict[str, Any]]:
    """Return the top nodes by normalised degree centrality.

    Args:
        graph: Reference graph.
        top_k: Maximum rows.

    Returns:
        Mappings with ``node``, ``centrality``, ``out_degree`` and
        ``in_degree``.
    """
    ranking: list[dict[str, Any]] = []
    for node, score in graph.degree_centrality()[: max(1, int(top_k))]:
        ranking.append(
            {
                "node": node,
                "centrality": score,
                "out_degree": graph.out_degree(node),
                "in_degree": graph.in_degree(node),
            }
        )
    return ranking


def rank_flows(path: Path | str, salt: str = "", top_k: int = 10) -> list[dict[str, Any]]:
    """Read flows, build the graph and rank its nodes.

    Args:
        path: Flow JSONL.
        salt: Optional pseudonymisation salt.
        top_k: Maximum rows.

    Returns:
        Centrality ranking.
    """
    return centrality_ranking(build_graph(read_flows(path), salt=salt), top_k=top_k)


def write_crown_jewels(ranking: Iterable[Mapping[str, Any]], path: Path | str) -> Path:
    """Persist a centrality ranking as crown-jewel scores.

    Args:
        ranking: Rows from :func:`centrality_ranking`.
        path: Destination JSON.

    Returns:
        The written path.
    """
    hosts = {
        str(row.get("node", "")): {
            "score": float(row.get("centrality", 0.0) or 0.0),
            "out_degree": int(row.get("out_degree", 0) or 0),
            "in_degree": int(row.get("in_degree", 0) or 0),
        }
        for row in ranking
        if str(row.get("node", ""))
    }
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, {"schema": "reference-crown-jewels/v1", "hosts": hosts})
    return destination


def diff_against_engagement(
    ranking: Iterable[Mapping[str, Any]], engagement_nodes: Iterable[str]
) -> dict[str, list[str]]:
    """Compare reference-central nodes with engagement graph nodes.

    Args:
        ranking: Reference ranking rows.
        engagement_nodes: Node names present in the engagement graph.

    Returns:
        Mapping with ``shared``, ``reference_only`` and
        ``engagement_only``.
    """
    reference = {str(row.get("node", "")) for row in ranking if str(row.get("node", ""))}
    engagement = {str(node) for node in engagement_nodes if str(node)}
    return {
        "shared": sorted(reference & engagement),
        "reference_only": sorted(reference - engagement),
        "engagement_only": sorted(engagement - reference),
    }
