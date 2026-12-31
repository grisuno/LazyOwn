"""Prompt packs: idempotent marker blocks, exact-byte restore, legacy detect."""

from __future__ import annotations

from modules.lazy_promptpacks import PromptPackManager, block_for, block_names, find_block


def _manager(tmp_path) -> PromptPackManager:
    return PromptPackManager(state_path=tmp_path / "state.json", legacy_signatures=["ZERO-SIG"])


def test_apply_is_idempotent(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("# my notes\n")
    mgr = _manager(tmp_path)
    first = mgr.apply(target, "pack_a", "alpha body")
    second = mgr.apply(target, "pack_a", "alpha body")
    assert first["action"] == "applied" and first["verified"] is True
    assert second["action"] == "unchanged"
    text = target.read_text()
    assert text.count("LAZYOWN-PACK:BEGIN pack_a") == 1
    assert "# my notes" in text


def test_apply_replaces_changed_block(tmp_path) -> None:
    target = tmp_path / "CLAUDE.md"
    target.write_text("original\n")
    mgr = _manager(tmp_path)
    mgr.apply(target, "pack_a", "v1")
    result = mgr.apply(target, "pack_a", "v2")
    assert result["action"] == "replaced"
    text = target.read_text()
    assert "v2" in text and "v1" not in text
    assert text.startswith("original")


def test_backup_is_exact_bytes_and_restore_round_trips(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    original = "# keep me\n\nwith trailing details\n"
    target.write_text(original)
    mgr = _manager(tmp_path)
    applied = mgr.apply(target, "pack_a", "body")
    assert applied["backup"]
    mgr.apply(target, "pack_b", "other")
    restored = mgr.restore(target)
    assert restored["restored"] is True
    assert target.read_text() == original


def test_remove_strips_only_the_named_block(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("free text\n")
    mgr = _manager(tmp_path)
    mgr.apply(target, "pack_a", "aaa")
    mgr.apply(target, "pack_b", "bbb")
    assert mgr.remove(target, "pack_a") is True
    text = target.read_text()
    assert "pack_a" not in text and "pack_b" in text and "free text" in text
    assert mgr.remove(target, "pack_a") is False


def test_truncated_block_is_not_eaten(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("<!-- LAZYOWN-PACK:BEGIN half -->\nbody without end\n# tail stays\n")
    mgr = _manager(tmp_path)
    assert find_block(target.read_text(), "half") is None
    mgr.apply(target, "half", "complete")
    text = target.read_text()
    assert "# tail stays" in text
    assert text.count("LAZYOWN-PACK:BEGIN half") == 2


def test_legacy_signatures_detected_outside_blocks(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("old injection ZERO-SIG here\n")
    mgr = _manager(tmp_path)
    assert mgr.legacy_blocks(target) == ["ZERO-SIG"]
    mgr.apply(target, "pack_a", "clean body")
    assert mgr.legacy_blocks(target) == ["ZERO-SIG"]


def test_invalid_pack_name_is_rejected(tmp_path) -> None:
    mgr = _manager(tmp_path)
    try:
        mgr.apply(tmp_path / "x.md", "bad name!", "body")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_block_names_lists_complete_blocks_only(tmp_path) -> None:
    text = block_for("a", "1") + "\n" + block_for("b", "2") + "\n<!-- LAZYOWN-PACK:BEGIN c -->\n"
    assert block_names(text) == ["a", "b"]


def test_status_reports_verification(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("x\n")
    mgr = _manager(tmp_path)
    mgr.apply(target, "pack_a", "body")
    rows = mgr.status([target])
    assert rows[0]["blocks"] == ["pack_a"]
    assert rows[0]["verified"] == {"pack_a": True}


def test_loop_prompt_pack_feeds_prompt_store(tmp_path, monkeypatch) -> None:
    import modules.loop.prompt_store as prompt_store
    import modules.orchestrator_config as oc

    target = tmp_path / "AGENTS.md"
    mgr = PromptPackManager(state_path=tmp_path / "state.json")
    mgr.apply(target, "loop-planner", "planner body from pack")
    monkeypatch.setattr(prompt_store, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(oc, "prompt_packs_config", lambda: {"targets": [str(target)]})
    assert prompt_store.override("planner") == "planner body from pack"
    prompt_store.set_override("planner", "explicit wins {{Goal}}")
    assert prompt_store.override("planner") == "explicit wins {{Goal}}"


def test_block_body_round_trip() -> None:
    from modules.lazy_promptpacks import block_body

    text = block_for("pack_a", "line one\nline two")
    assert block_body(text, "pack_a") == "line one\nline two"
    assert block_body(text, "missing") == ""
