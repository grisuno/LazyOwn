"""External sync contracts: recursive validation, atomic swap, provenance.

Regression coverage for the three failure modes that made every gym sync
unreliable: non-recursive artefact probing (Atomic Red Team), non-atomic
destination replacement, and a ``--refresh-existing`` path that could never
find ``.git`` after the canonical tree had been stripped.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import modules.external_sync as es  # noqa: E402


def _git(repo: Path, *argv: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *argv], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _make_local_repo(path: Path, content: str) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "test")
    atom = path / "atomics" / "T1003.001"
    atom.mkdir(parents=True)
    (atom / "T1003.001.yaml").write_text(content, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "first")
    return _git(path, "rev-parse", "HEAD")


def test_validate_tree_recurses_into_technique_directories(tmp_path):
    tree = tmp_path / "tree"
    (tree / "atomics" / "T1003.001").mkdir(parents=True)
    (tree / "atomics" / "T1003.001" / "T1003.001.yaml").write_text("id: T1003.001\n", encoding="utf-8")
    assert es.validate_tree(tree, es.SOURCES["atomic-red-team"]) == 1


def test_validate_mitre_requires_stix_bundles_not_root_index(tmp_path):
    root_only = tmp_path / "root_only"
    root_only.mkdir()
    (root_only / "index.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        es.validate_tree(root_only, es.SOURCES["mitre"])

    with_bundle = tmp_path / "with_bundle"
    (with_bundle / "enterprise-attack").mkdir(parents=True)
    (with_bundle / "enterprise-attack" / "enterprise-attack.json").write_text("{}", encoding="utf-8")
    assert es.validate_tree(with_bundle, es.SOURCES["mitre"]) == 1


def test_replace_dest_swaps_by_rename_and_persists_provenance(tmp_path):
    src = tmp_path / "staged"
    src.mkdir()
    (src / "payload.yaml").write_text("new", encoding="utf-8")
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "payload.yaml").write_text("old", encoding="utf-8")

    es.replace_dest(src, dest, "dest", {"commit": "a" * 40, "source": "atomic-red-team"})

    assert (dest / "payload.yaml").read_text(encoding="utf-8") == "new"
    manifest = json.loads((dest / es.PROVENANCE_FILE).read_text(encoding="utf-8"))
    assert manifest["commit"] == "a" * 40
    assert not list(tmp_path.glob(".dest.*"))


def test_replace_dest_failure_keeps_old_destination(tmp_path, monkeypatch):
    src = tmp_path / "staged"
    src.mkdir()
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "payload.yaml").write_text("old", encoding="utf-8")

    def broken_copytree(_src, _dest):
        raise OSError("disk full")

    monkeypatch.setattr(es.shutil, "copytree", broken_copytree)
    with pytest.raises(OSError):
        es.replace_dest(src, dest, "dest", {"commit": "a" * 40})

    assert (dest / "payload.yaml").read_text(encoding="utf-8") == "old"


def test_refresh_existing_clone_uses_manifest_not_dot_git(tmp_path, monkeypatch):
    dest = tmp_path / "mitre"
    dest.mkdir()
    es.write_provenance(dest, {"repo": es.SOURCES["mitre"]["repo"], "commit": "a" * 40, "ref": ""})
    assert not (dest / ".git").exists()

    monkeypatch.setattr(es, "remote_head", lambda _repo: "a" * 40)
    assert es.refresh_existing_clone(dest, es.SOURCES["mitre"]["repo"]) is True

    monkeypatch.setattr(es, "remote_head", lambda _repo: "b" * 40)
    assert es.refresh_existing_clone(dest, es.SOURCES["mitre"]["repo"]) is False


def test_clone_source_pins_a_full_commit(tmp_path):
    repo = tmp_path / "upstream"
    first = _make_local_repo(repo, "id: first\n")
    atom = repo / "atomics" / "T1003.001" / "T1003.001.yaml"
    atom.write_text("id: second\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "second")
    second = _git(repo, "rev-parse", "HEAD")
    assert first != second

    staging = tmp_path / "staging"
    staging.mkdir()
    tree, head = es.clone_source(str(repo), staging, ref=first)
    assert head == first
    assert (tree / "atomics" / "T1003.001" / "T1003.001.yaml").read_text(encoding="utf-8") == "id: first\n"


def test_clone_source_rejects_arg_injection_in_ref(tmp_path):
    with pytest.raises(SystemExit):
        es.clone_source("https://example.invalid/repo.git", tmp_path, ref="--upload-pack=id")


def test_sync_source_writes_manifest_and_refresh_honours_pin(tmp_path, monkeypatch):
    dest = tmp_path / "atomic-red-team"
    monkeypatch.setattr(es, "canonical_dest", lambda _subdir: dest)

    def fake_clone(_repo, staging, ref=""):
        tree = staging / "repo"
        (tree / "atomics" / "T1003.001").mkdir(parents=True)
        (tree / "atomics" / "T1003.001" / "T1003.001.yaml").write_text("id: T1003.001\n", encoding="utf-8")
        return tree, "a" * 40

    monkeypatch.setattr(es, "clone_source", fake_clone)
    assert es.sync_source("atomic-red-team", False, pin="a" * 40) is True

    manifest = json.loads((dest / es.PROVENANCE_FILE).read_text(encoding="utf-8"))
    assert manifest["commit"] == "a" * 40
    assert manifest["ref"] == "a" * 40
    assert es.refresh_existing_clone(dest, es.SOURCES["atomic-red-team"]["repo"]) is True
