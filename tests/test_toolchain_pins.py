"""External toolchain pins: lock diff, external SBOM and rebuild comparison."""

from __future__ import annotations

from modules.toolchain_pins import (
    build_external_sbom,
    collect_lock,
    compare_artifacts,
    diff_locks,
)


def test_collect_lock_shape_and_diff(tmp_path):
    lock = collect_lock(tmp_path)
    assert lock["schema"] == 1
    assert set(lock) >= {"tools", "flags", "repositories"}
    assert diff_locks(lock, lock) == []
    other = {**lock, "tools": {**lock["tools"], "gcc": "other"}}
    assert any("tools.gcc" in item for item in diff_locks(lock, other))


def test_external_sbom_includes_tools_and_repositories():
    lock = {
        "tools": {"gcc": "gcc 16.2"},
        "flags": {"CFLAGS": "-O2"},
        "repositories": {"beacon": "a" * 40},
    }
    sbom = build_external_sbom(lock)
    assert sbom["bomFormat"] == "CycloneDX"
    assert len(sbom["components"]) == 2
    assert any(c["name"] == "beacon" and c["version"] == "a" * 40 for c in sbom["components"])
    assert any("CFLAGS" in prop["value"] for prop in sbom["properties"])


def test_compare_artifacts_detects_changes(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (first / "same.bin").write_bytes(b"abc")
    (second / "same.bin").write_bytes(b"abc")
    (first / "chg.bin").write_bytes(b"one")
    (second / "chg.bin").write_bytes(b"two")
    result = compare_artifacts(first, second)
    assert result["identical"] == ["same.bin"]
    assert result["changed"] == ["chg.bin"]
