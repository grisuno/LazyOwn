"""Addon requires_files paths resolve against the addon working directory."""

from __future__ import annotations

from core.addon_args import resolve_required_file


def test_requires_file_relative_to_install_path(tmp_path, monkeypatch) -> None:
    (tmp_path / "modules").mkdir()
    (tmp_path / "sessions").mkdir()
    target = tmp_path / "sessions" / "vulns_192.168.122.127.nmap"
    target.write_text("scan", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    resolved = resolve_required_file("../sessions/vulns_192.168.122.127.nmap", "modules")
    assert resolved.is_file()
    assert resolved.resolve() == target.resolve()


def test_requires_file_absolute_and_plain_paths(tmp_path) -> None:
    target = tmp_path / "artifact.txt"
    target.write_text("x", encoding="utf-8")
    assert resolve_required_file(str(target), "modules").is_file()
    assert resolve_required_file("artifact.txt") == resolve_required_file("artifact.txt", "")


def test_vulnbot_groq_artifact_resolves_from_repo_root() -> None:
    candidate = resolve_required_file("../sessions/vulns_192.168.122.127.nmap", "modules")
    assert candidate.name == "vulns_192.168.122.127.nmap"
    assert candidate.parent.name == "sessions"
