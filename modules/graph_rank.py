"""Graph ranking algorithm shared by surface and intelligence projections."""

from __future__ import annotations


def pagerank(
    ids: list[str],
    pairs: list[tuple[str, str]],
    alpha: float = 0.85,
    max_iter: int = 100,
    tol: float = 1e-6,
) -> dict[str, float]:
    """Compute PageRank over node ids and directed pairs.

    Args:
        ids: Node identifiers to rank.
        pairs: Directed ``(source, target)`` edges; unknown ids and self-loops
            are ignored.
        alpha: Damping factor.
        max_iter: Iteration ceiling.
        tol: L1 convergence threshold.

    Returns:
        Mapping from every input id to its PageRank score, or ``{}`` when
        ``ids`` is empty.
    """
    n = len(ids)
    if not n:
        return {}
    index = {nid: i for i, nid in enumerate(ids)}
    out_links: dict[int, list[int]] = {i: [] for i in range(n)}
    for src, dst in pairs:
        if src in index and dst in index and src != dst:
            out_links[index[src]].append(index[dst])
    rank = [1.0 / n] * n
    for _ in range(max_iter):
        nxt = [(1.0 - alpha) / n] * n
        dangling = sum(rank[i] for i in range(n) if not out_links[i])
        for i in range(n):
            nxt[i] += alpha * dangling / n
        for i in range(n):
            if out_links[i]:
                share = alpha * rank[i] / len(out_links[i])
                for j in out_links[i]:
                    nxt[j] += share
        if sum(abs(nxt[i] - rank[i]) for i in range(n)) < tol:
            rank = nxt
            break
        rank = nxt
    return {nid: rank[index[nid]] for nid in ids}


__all__ = ["pagerank"]
