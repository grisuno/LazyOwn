"""Convert a recorded reference transcript into loop-shaped traces.

The distiller already knows how to read a loop exploration graph plus a
traffic stream. This module adapts an external transcript to exactly that
shape so the same validation and YAML output apply, and it keeps every
unmapped tool step out of the result with an explicit reason.

Outputs are local-only: chains are written disabled under the caller's
directory, never into the repository catalogue.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

MAX_OUTPUT_CHARS = 4000
MAX_FACT_CHARS = 140
_DEFAULT_NODE_PRIORITY = 5
_DIGEST_CHARS = 12


def load_verb_map(path: Path | str) -> dict[str, str]:
    """Load the local recorded-tool to LazyOwn-verb mapping.

    Args:
        path: YAML file with a ``verbs`` mapping.

    Returns:
        Lower-case tool name to verb; empty when unreadable.
    """
    try:
        import yaml
    except ImportError:
        return {}
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    entries = data.get("verbs", data) if isinstance(data, dict) else {}
    mapping: dict[str, str] = {}
    if isinstance(entries, dict):
        for tool, verb in entries.items():
            text = str(verb or "").strip()
            if text:
                mapping[str(tool).strip().lower()] = text
    return mapping


def _digest(command: str) -> str:
    return hashlib.sha256(command.encode()).hexdigest()[:_DIGEST_CHARS]


def to_loop_rows(
    rows: Iterable[Mapping[str, Any]], verb_map: Mapping[str, str]
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, int]]:
    """Adapt transcript rows to a traffic stream and a minimal graph.

    Args:
        rows: Transcript mappings with ``tool`` (or ``command``),
            optional ``args``, ``output`` and ``ts``.
        verb_map: Recorded tool to LazyOwn verb.

    Returns:
        ``(traffic, graph, stats)`` where stats counts ``mapped``,
        ``skipped_unknown`` and ``skipped_empty``.
    """
    traffic: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = [
        {
            "node_id": 1,
            "kind": "goal",
            "text": "reference objective",
            "state": "done",
            "priority": _DEFAULT_NODE_PRIORITY,
            "meta": {},
        }
    ]
    edges: list[dict[str, Any]] = []
    stats = {"mapped": 0, "skipped_unknown": 0, "skipped_empty": 0}
    intent_id = 2
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        tool = str(row.get("tool", "") or "").strip()
        if not tool:
            command = str(row.get("command", "") or "").strip()
            tool = command.split()[0] if command else ""
        verb = verb_map.get(tool.lower(), "")
        if not verb:
            stats["skipped_unknown"] += 1
            continue
        args = str(row.get("args", "") or "").strip()
        command = f"{verb} {args}".strip()
        output = str(row.get("output", "") or "")[:MAX_OUTPUT_CHARS]
        if not output.strip():
            stats["skipped_empty"] += 1
            continue
        try:
            ts = float(row.get("ts", 0.0) or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        intent_node = intent_id
        nodes.append(
            {
                "node_id": intent_node,
                "kind": "intent",
                "text": f"{verb} step",
                "state": "done",
                "priority": _DEFAULT_NODE_PRIORITY,
                "meta": {"tool_class": verb},
            }
        )
        edges.append({"src": 1, "dst": intent_node, "kind": "spawns"})
        fact_node = intent_id + 1
        nodes.append(
            {
                "node_id": fact_node,
                "kind": "fact",
                "text": output[:MAX_FACT_CHARS],
                "state": "done",
                "priority": _DEFAULT_NODE_PRIORITY,
                "meta": {},
            }
        )
        edges.append({"src": intent_node, "dst": fact_node, "kind": "yields"})
        intent_id += 2
        traffic.append(
            {
                "ts": ts,
                "kind": "bash",
                "command": command,
                "output": output,
                "preview": output[:200],
                "truncated": len(output) >= MAX_OUTPUT_CHARS,
                "bytes": len(output),
                "digest": _digest(command),
                "template": "",
                "meta": {"worker": "reference", "intent": intent_node},
            }
        )
        stats["mapped"] += 1
    graph = {"seq": len(nodes), "nodes": nodes, "edges": edges, "anchors": {}}
    return traffic, graph, stats


def _read_transcript(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        handle = Path(path).open("r", encoding="utf-8", errors="ignore")
    except OSError:
        return rows
    with handle:
        for line in handle:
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


def import_transcript(
    transcript: Path | str,
    verb_map_path: Path | str,
    output_dir: Path | str,
    task: str = "t0001",
) -> dict[str, Any]:
    """Distill one transcript into a validated, disabled chain YAML.

    Args:
        transcript: JSONL transcript file.
        verb_map_path: Local tool-to-verb YAML.
        output_dir: Local directory for the chain and scratch traces.
        task: Synthetic task id used for the scratch trace files.

    Returns:
        Summary with ``steps``, ``written``, ``chains``, ``skipped`` and
        ``errors``.
    """
    from modules.chain_distill import distill

    rows = _read_transcript(Path(transcript))
    verb_map = load_verb_map(verb_map_path)
    traffic, graph, stats = to_loop_rows(rows, verb_map)
    summary: dict[str, Any] = {
        "steps": len(traffic),
        "written": False,
        "chains": "",
        "skipped": stats["skipped_unknown"] + stats["skipped_empty"],
        "errors": [],
    }
    if not traffic:
        summary["errors"].append("no mapped steps")
        return summary
    base = Path(output_dir)
    scratch = base / "_traces" / task
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / f"exp_{task}.json").write_text(json.dumps(graph, indent=2), encoding="utf-8")
    (scratch / f"traffic_{task}.jsonl").write_text(
        "\n".join(json.dumps(row) for row in traffic) + "\n", encoding="utf-8"
    )
    report = distill(task, sessions_dir=base / "_traces", write=True, chains_dir=base)
    summary["chains"] = report.chain_name
    summary["written"] = bool(report.path)
    summary["errors"] = list(report.errors)
    return summary
