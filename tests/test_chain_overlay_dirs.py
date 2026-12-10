import os

from modules import chain_registry


def _chain(path, name, extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"name: {name}\nversion: 2\n{extra}steps:\n  - id: s1\n    run: \"echo {name}\"\n",
        encoding="utf-8",
    )


def test_chain_dirs_env_and_config(monkeypatch, tmp_path):
    extra = tmp_path / "extra"
    monkeypatch.setenv("LAZYOWN_CHAIN_DIRS", os.pathsep.join([str(extra), str(extra)]))
    monkeypatch.setattr("modules.orchestrator_config.chains_config", lambda: {"extra_dirs": []})
    dirs = chain_registry.chain_dirs()
    assert dirs[0] == chain_registry.CHAINS_DIR
    assert dirs.count(extra) == 1


def test_load_all_merges_and_primary_wins(tmp_path):
    primary = tmp_path / "primary"
    extra = tmp_path / "extra"
    _chain(primary / "base.yaml", "base")
    _chain(extra / "child.yaml", "child", extra="extends: base\n")
    _chain(primary / "dup.yaml", "dup")
    _chain(extra / "dup.yaml", "dup")
    merged = chain_registry.load_all([primary, extra])
    assert set(merged) == {"base", "child", "dup"}
    assert merged["child"].extends == "base"
    assert merged["dup"].source == str(primary / "dup.yaml")
    assert chain_registry.get("child", [primary, extra]) is not None


def test_scan_all_lists_sources_without_duplicates(tmp_path):
    primary = tmp_path / "primary"
    extra = tmp_path / "extra"
    _chain(primary / "dup.yaml", "dup")
    _chain(extra / "dup.yaml", "dup")
    _chain(extra / "other.yaml", "other")
    rows = chain_registry.scan_all([primary, extra])
    names = [row["name"] for row in rows]
    assert names == ["dup", "other"]
    assert rows[0]["source"] == str(primary / "dup.yaml")


def test_scan_all_prefers_enabled_overlay_over_disabled_primary(tmp_path):
    primary = tmp_path / "primary"
    extra = tmp_path / "extra"
    _chain(primary / "dup.yaml", "dup", extra="enabled: false\n")
    _chain(extra / "dup.yaml", "dup")
    rows = chain_registry.scan_all([primary, extra])
    assert len(rows) == 1
    assert rows[0]["source"] == str(extra / "dup.yaml")
    assert rows[0]["enabled"] is True
    assert chain_registry.get("dup", [primary, extra]) is not None


def test_cross_directory_extends_validates(tmp_path):
    primary = tmp_path / "primary"
    extra = tmp_path / "extra"
    _chain(primary / "base.yaml", "base")
    _chain(extra / "child.yaml", "child", extra="extends: base\n")
    errors = chain_registry.validate_chain(
        {"name": "child", "extends": "base", "steps": [{"id": "s", "run": "echo x"}]},
        filename="child",
        chains_dir=[primary, extra],
    )
    assert errors == []
