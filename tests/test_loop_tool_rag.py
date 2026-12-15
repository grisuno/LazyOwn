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


def test_tokenize_drops_short_and_stop_words():
    assert tokenize("The credentials FROM target") == ["credentials", "target"]
