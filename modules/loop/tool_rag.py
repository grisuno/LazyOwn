"""Lexical Tool RAG projection over an already-bound tool list.

The projection only removes tools: it never adds an unbound tool, rewrites a
description or reads a store. Core coordination tools stay regardless of the
query, and a small catalogue passes through whole. Off by default.
"""

from __future__ import annotations

import math
import re

CORE_TOOLS = frozenset(
    {
        "add_hint",
        "add_intent",
        "add_task_scope",
        "coverage",
        "finish",
        "finish_plan",
        "get_intent_context",
        "graph_overview",
        "graph_state",
        "job_output",
        "job_status",
        "kill_work",
        "lease_status",
        "list_assets",
        "list_capabilities",
        "list_hypotheses",
        "node_detail",
        "prove_goal",
        "record_capability",
        "record_fact",
        "report_finding",
        "report_planning_wait",
        "run_command",
        "search_all_worker_traces",
        "shell_open",
        "shell_send",
        "steer_work",
        "task_brief",
        "wait_for_lease",
    }
)
DEFAULT_TOP_K = 12
MIN_CATALOG = 20
_SPLIT = re.compile(r"[\W_]+", re.UNICODE)


def tokenize(text: str) -> list[str]:
    """Return lowercase alphanumeric tokens; underscores split words."""
    return [token for token in _SPLIT.split(str(text or "").lower()) if token]


def bm25_scores(query: str, documents: list[tuple[str, str]], k1: float = 1.2, b: float = 0.75) -> list[float]:
    """Score documents against a query with BM25.

    Args:
        query: Retrieval query.
        documents: ``(name, text)`` pairs in catalogue order.
        k1: Term-frequency saturation.
        b: Length-normalisation factor.

    Returns:
        One score per document, in the same order.
    """
    query_tokens = list(dict.fromkeys(tokenize(query)))
    if not documents or not query_tokens:
        return [0.0 for _ in documents]
    tokenized = [tokenize(f"{name} {text}") for name, text in documents]
    lengths = [len(tokens) for tokens in tokenized]
    avg_length = sum(lengths) / max(1, len(lengths))
    doc_frequency: dict[str, int] = {}
    for tokens in tokenized:
        for token in set(tokens):
            doc_frequency[token] = doc_frequency.get(token, 0) + 1
    total = max(1, len(documents))
    scores: list[float] = []
    for tokens, length in zip(tokenized, lengths, strict=True):
        counts: dict[str, int] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        for token in query_tokens:
            frequency = counts.get(token, 0)
            if not frequency:
                continue
            df = doc_frequency.get(token, 0)
            idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
            denom = frequency + k1 * (1 - b + b * (length / avg_length if avg_length else 1))
            score += idf * (frequency * (k1 + 1)) / denom
        scores.append(score)
    return scores


def project_names(
    names: list[str],
    query: str,
    *,
    descriptions: dict[str, str] | None = None,
    parameters: dict[str, list[str]] | None = None,
    core: frozenset[str] = CORE_TOOLS,
    top_k: int = DEFAULT_TOP_K,
    min_catalog: int = MIN_CATALOG,
) -> list[str]:
    """Project a bound tool-name list by relevance.

    Args:
        names: Bound tool names in catalogue order.
        query: Retrieval query.
        descriptions: Optional name to description mapping.
        parameters: Optional name to parameter-name mapping.
        core: Names always kept and never counted against ``top_k``.
        top_k: Non-core tools kept.
        min_catalog: Catalogues smaller than this pass through whole.

    Returns:
        The kept names in their original order.
    """
    unique = list(dict.fromkeys(str(name) for name in names))
    k = max(1, int(top_k or DEFAULT_TOP_K))
    if len(unique) < max(0, int(min_catalog or MIN_CATALOG)) or not tokenize(query):
        return unique
    descriptions = descriptions or {}
    parameters = parameters or {}
    documents: list[tuple[str, str]] = []
    for name in unique:
        text = descriptions.get(name, "")
        extra = parameters.get(name) or []
        if extra:
            text = f"{text} {' '.join(str(item) for item in extra)}".strip()
        documents.append((name, text))
    scores = bm25_scores(query, documents)
    ranked = sorted(
        ((score, name) for score, (name, _text) in zip(scores, documents, strict=True)),
        key=lambda row: (-row[0], row[1]),
    )
    keep = {name for name in unique if name in core}
    selected = 0
    for score, name in ranked:
        if name in keep:
            continue
        if selected >= k:
            break
        if score <= 0:
            continue
        keep.add(name)
        selected += 1
    return [name for name in unique if name in keep]


def project_specs(
    specs: list[dict],
    query: str,
    *,
    core: frozenset[str] = CORE_TOOLS,
    top_k: int = DEFAULT_TOP_K,
    min_catalog: int = MIN_CATALOG,
) -> list[dict]:
    """Project OpenAI-style tool specs by relevance.

    Args:
        specs: Tool specs carrying ``name`` and ``description``.
        query: Retrieval query.
        core: Names always kept.
        top_k: Non-core tools kept.
        min_catalog: Catalogs at or below this size pass through whole.

    Returns:
        The kept specs in their original order.
    """
    by_name = {str(spec.get("name", "")): spec for spec in specs}
    descriptions = {name: str(spec.get("description", "")) for name, spec in by_name.items()}
    parameters: dict[str, list[str]] = {}
    for name, spec in by_name.items():
        schema = spec.get("parameters")
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if isinstance(properties, dict):
            parameters[name] = [str(key) for key in properties]
    kept = project_names(
        list(by_name),
        query,
        descriptions=descriptions,
        parameters=parameters,
        core=core,
        top_k=top_k,
        min_catalog=min_catalog,
    )
    return [by_name[name] for name in kept]


def settings() -> dict:
    """Return the resolved Tool RAG configuration."""
    try:
        from modules import orchestrator_config

        return orchestrator_config.loop_intel_config("tool_rag")
    except Exception:
        return {"enabled": False, "top_k": DEFAULT_TOP_K}


def enabled() -> bool:
    """Return whether Tool RAG is enabled."""
    return bool(settings().get("enabled", False))


def configured_top_k() -> int:
    """Return the configured non-core tool budget."""
    try:
        return max(1, int(settings().get("top_k", DEFAULT_TOP_K) or DEFAULT_TOP_K))
    except (TypeError, ValueError):
        return DEFAULT_TOP_K
