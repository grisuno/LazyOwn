"""Tool RAG projection contract."""

from __future__ import annotations

from modules.loop.tool_rag import CORE_TOOLS, project_names, project_specs, tokenize


def _catalog(size: int = 30) -> list[str]:
    names = ["run_command", "add_intent", "graph_overview"]
    names += [f"tool_{index}" for index in range(size - len(names))]
    return names


def test_small_catalog_and_empty_query_pass_through():
    names = _catalog(10)
    assert project_names(names, "dump credentials", min_catalog=20) == names
    large = _catalog(30)
    assert project_names(large, "") == large


def test_core_tools_survive_and_relevant_tools_are_kept():
    names = _catalog(30)
    descriptions = {name: "generic helper" for name in names}
    descriptions["tool_7"] = "dump credentials from the target secretsdump"
    kept = project_names(names, "dump credentials", descriptions=descriptions, top_k=2, min_catalog=20)
    assert set(CORE_TOOLS) & set(names) <= set(kept)
    assert "tool_7" in kept
    assert len([name for name in kept if name not in CORE_TOOLS]) <= 2


def test_projection_never_adds_a_name():
    names = _catalog(30)
    kept = project_names(names, "anything at all", top_k=1)
    assert set(kept) <= set(names)


def test_specs_projection_preserves_catalog_order():
    specs = [
        {"name": "run_command", "description": "run one command"},
        {"name": "noise_a", "description": "random unrelated helper"},
        {"name": "secretsdump_tool", "description": "dump credentials and hashes"},
    ] + [{"name": f"filler_{i}", "description": "filler"} for i in range(20)]
    kept = project_specs(specs, "dump credentials", top_k=2)
    names = [spec["name"] for spec in kept]
    assert names == [spec["name"] for spec in specs if spec["name"] in names]
    assert "secretsdump_tool" in names
    assert "run_command" in names


def test_tokenize_splits_on_non_alphanumerics():
    assert tokenize("SQL_injection FROM target-7") == ["sql", "injection", "from", "target", "7"]


def test_min_catalog_boundary_projects_at_exactly_the_threshold():
    names = _catalog(20)
    kept = project_names(names, "dump credentials", min_catalog=20)
    assert kept != names
    assert set(kept) == set(CORE_TOOLS) & set(names)


def test_parameter_names_feed_retrieval():
    names = _catalog(30)
    kept = project_names(names, "secretsdump", parameters={"tool_7": ["secretsdump"]}, top_k=1)
    assert "tool_7" in kept


def test_score_ties_break_on_name_not_catalog_position():
    names = ["zzz_tool", "aaa_tool"] + [f"filler_{index}" for index in range(20)]
    descriptions = {"zzz_tool": "alpha", "aaa_tool": "alpha"}
    kept = project_names(names, "alpha", descriptions=descriptions, top_k=1)
    assert "aaa_tool" in kept
    assert "zzz_tool" not in kept


def test_core_tools_do_not_consume_the_non_core_budget():
    names = ["run_command", "tool_7"] + [f"filler_{index}" for index in range(20)]
    descriptions = {"run_command": "dump credentials", "tool_7": "dump credentials"}
    kept = project_names(names, "dump credentials", descriptions=descriptions, top_k=1)
    assert "tool_7" in kept


def test_zero_score_tools_are_not_kept():
    names = _catalog(30)
    kept = project_names(names, "dump credentials", descriptions={"tool_7": "dump credentials"}, top_k=12)
    assert [name for name in kept if name not in CORE_TOOLS] == ["tool_7"]


def test_default_k1_matches_the_bm25_constant():
    from modules.loop.tool_rag import bm25_scores

    documents = [("a", "alpha beta gamma"), ("b", "alpha")]
    assert bm25_scores("alpha beta", documents) == bm25_scores("alpha beta", documents, k1=1.2)


def test_lease_tools_stay_in_the_core_set():
    from modules.loop.tool_rag import CORE_TOOLS

    assert {"lease_status", "wait_for_lease"} <= CORE_TOOLS
