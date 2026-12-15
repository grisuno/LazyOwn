"""Mutation runner for the loop Tool RAG projection contract.

Each mutant attacks one guarantee: the projection only removes tools, core
tools never consume the budget, parameter names feed retrieval, ties are
deterministic, zero-score tools stay out, the catalogue threshold and the
BM25 constants hold, and an empty query passes the catalogue through.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "tokenizer_keeps_underscores": {
        "file": "modules/loop/tool_rag.py",
        "description": "Stop splitting underscored identifiers into words",
        "old": '_SPLIT = re.compile(r"[\\W_]+", re.UNICODE)',
        "new": '_SPLIT = re.compile(r"\\W+", re.UNICODE)',
        "expected": "test_tokenize_splits_on_non_alphanumerics must fail",
    },
    "min_catalog_boundary_off": {
        "file": "modules/loop/tool_rag.py",
        "description": "Pass a catalogue of exactly the threshold through",
        "old": "    if len(unique) < max(0, int(min_catalog or MIN_CATALOG)) or not tokenize(query):",
        "new": "    if len(unique) <= max(0, int(min_catalog or MIN_CATALOG)) or not tokenize(query):",
        "expected": "test_min_catalog_boundary_projects_at_exactly_the_threshold must fail",
    },
    "tie_break_by_catalog_order": {
        "file": "modules/loop/tool_rag.py",
        "description": "Break score ties by catalogue position instead of name",
        "old": "        key=lambda row: (-row[0], row[1]),",
        "new": "        key=lambda row: (-row[0],),",
        "expected": "test_score_ties_break_on_name_not_catalog_position must fail",
    },
    "parameters_ignored": {
        "file": "modules/loop/tool_rag.py",
        "description": "Score tools without their parameter names",
        "old": "        extra = parameters.get(name) or []",
        "new": "        extra = []",
        "expected": "test_parameter_names_feed_retrieval must fail",
    },
    "core_consumes_budget": {
        "file": "modules/loop/tool_rag.py",
        "description": "Let core tools count against the non-core budget",
        "old": "        if name in keep:\n            continue",
        "new": "        if False:\n            continue",
        "expected": "test_core_tools_do_not_consume_the_non_core_budget must fail",
    },
    "zero_score_kept": {
        "file": "modules/loop/tool_rag.py",
        "description": "Keep irrelevant zero-score tools up to the budget",
        "old": "        if score <= 0:\n            continue",
        "new": "        if False:\n            continue",
        "expected": "test_zero_score_tools_are_not_kept must fail",
    },
    "empty_query_projects": {
        "file": "modules/loop/tool_rag.py",
        "description": "Project even when the query has no tokens",
        "old": " or not tokenize(query):",
        "new": " or False:",
        "expected": "test_small_catalog_and_empty_query_pass_through must fail",
    },
    "k1_default_changed": {
        "file": "modules/loop/tool_rag.py",
        "description": "Change the default BM25 term saturation",
        "old": "def bm25_scores(query: str, documents: list[tuple[str, str]], k1: float = 1.2, b: float = 0.75) -> list[float]:",
        "new": "def bm25_scores(query: str, documents: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75) -> list[float]:",
        "expected": "test_default_k1_matches_the_bm25_constant must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_tool_rag.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
