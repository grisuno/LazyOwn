"""Version parity gate rejects a canonical tag ahead of version.json."""

from __future__ import annotations

from pathlib import Path

from scripts import check_version_parity as parity


def _fixture(tmp_path: Path, version: str = "0.5.5") -> Path:
    (tmp_path / "version.json").write_text(f'{{"version": "{version}"}}\n', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text(f"# LazyOwn RedTeam Framework v{version}\n", encoding="utf-8")
    return tmp_path


def test_parity_accepts_matching_version_and_tag(monkeypatch, tmp_path, capsys):
    root = _fixture(tmp_path)
    monkeypatch.setattr(parity, "ROOT", root)
    monkeypatch.setattr(parity, "_tags", lambda: ["0.5.5", "vvvrelease/0.1.0"])
    assert parity.main() == 0
    assert "OK: version parity at 0.5.5" in capsys.readouterr().out


def test_parity_rejects_canonical_tag_ahead(monkeypatch, tmp_path, capsys):
    root = _fixture(tmp_path)
    monkeypatch.setattr(parity, "ROOT", root)
    monkeypatch.setattr(parity, "_tags", lambda: ["0.5.5", "0.5.6"])
    assert parity.main() == 1
    assert "points ahead of version.json" in capsys.readouterr().out
