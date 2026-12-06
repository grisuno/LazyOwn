"""Tests for the YAML-driven lab artefact provisioner."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

from modules import lab_artifacts


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fetcher(payload: bytes):
    def fetch(url, target, *, timeout, max_bytes, notify):
        Path(target).write_bytes(payload)

    return fetch


def _raise_fetcher(url, target, *, timeout, max_bytes, notify):
    raise AssertionError("fetcher must not run when the artefact already exists")


def _spec(specs, name):
    return specs[name]["artifacts"]


def test_no_spec_is_skipped():
    report = lab_artifacts.provision("missing", specs={})
    assert report["success"] is True
    assert report["skipped"] is True
    assert report["artifacts"] == []


def test_download_and_verify(tmp_path):
    payload = b"virtual-disk-bytes"
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {
                    "name": "disk",
                    "source": "http",
                    "url": "https://example.com/dc01.vdi",
                    "dest": "vm/dc01.vdi",
                    "sha256": _sha(payload),
                    "extract": "none",
                }
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs, fetcher=_fetcher(payload))
    target = tmp_path / "vm" / "dc01.vdi"
    assert report["success"] is True
    assert target.read_bytes() == payload
    row = report["artifacts"][0]
    assert row["status"] == "downloaded"
    assert row["verified"] is True


def test_idempotent_skip(tmp_path):
    payload = b"disk"
    target = tmp_path / "vm" / "dc01.vdi"
    target.parent.mkdir(parents=True)
    target.write_bytes(payload)
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {
                    "name": "disk",
                    "url": "https://example.com/dc01.vdi",
                    "dest": "vm/dc01.vdi",
                    "sha256": _sha(payload),
                    "extract": "none",
                }
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs, fetcher=_raise_fetcher)
    assert report["success"] is True
    assert report["artifacts"][0]["status"] == "skipped"


def test_checksum_mismatch(tmp_path):
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {
                    "name": "disk",
                    "url": "https://example.com/dc01.vdi",
                    "dest": "vm/dc01.vdi",
                    "sha256": "0" * 64,
                    "extract": "none",
                }
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs, fetcher=_fetcher(b"wrong"))
    assert report["success"] is False
    assert report["artifacts"][0]["status"] == "checksum"
    assert not (tmp_path / "vm" / "dc01.vdi").exists()


def test_zip_extract_traversal_rejected(tmp_path):
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("ok.txt", "safe")
        archive.writestr("../evil.txt", "pwn")
    specs = {
        "lab": {
            "root": str(tmp_path / "root"),
            "artifacts": [
                {
                    "name": "bundle",
                    "url": "https://example.com/bundle.zip",
                    "dest": "out",
                    "extract": "zip",
                }
            ],
        }
    }
    report = lab_artifacts.provision(
        "lab", specs=specs, fetcher=_fetcher(bundle.read_bytes())
    )
    assert report["success"] is False
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "root" / "evil.txt").exists()


def test_zip_extract_success(tmp_path):
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("nested/ok.txt", "safe")
    specs = {
        "lab": {
            "root": str(tmp_path / "root"),
            "artifacts": [
                {
                    "name": "bundle",
                    "url": "https://example.com/bundle.zip",
                    "dest": "out",
                    "extract": "zip",
                }
            ],
        }
    }
    report = lab_artifacts.provision(
        "lab", specs=specs, fetcher=_fetcher(bundle.read_bytes())
    )
    assert report["success"] is True
    assert (tmp_path / "root" / "out" / "nested" / "ok.txt").read_text() == "safe"
    assert report["artifacts"][0]["status"] == "extracted"


def test_destination_escape_rejected(tmp_path):
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {
                    "name": "bad",
                    "url": "https://example.com/x",
                    "dest": "../escape.vdi",
                    "extract": "none",
                }
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs, fetcher=_fetcher(b"x"))
    assert report["success"] is False
    assert report["artifacts"][0]["status"] == "error"
    assert "escapes" in report["artifacts"][0]["error"]


def test_unconfigured_url(tmp_path):
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {"name": "disk", "url": "", "dest": "vm/dc01.vdi", "extract": "none"}
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs)
    assert report["success"] is False
    assert report["artifacts"][0]["status"] == "unconfigured"
    assert "lab_artifacts.yaml" in report["artifacts"][0]["error"]


def test_optional_failure_keeps_success(tmp_path):
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {
                    "name": "bonus",
                    "url": "https://example.com/x",
                    "dest": "bonus.bin",
                    "extract": "none",
                    "optional": True,
                }
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs, fetcher=_fetcher(b"x"))
    assert report["success"] is True


def test_git_source_skips_existing(tmp_path):
    existing = tmp_path / "repo"
    existing.mkdir()
    (existing / "README.md").write_text("ok")
    specs = {
        "lab": {
            "root": str(tmp_path),
            "artifacts": [
                {"name": "repo", "source": "git", "url": "https://example.com/r.git", "dest": "repo"}
            ],
        }
    }
    report = lab_artifacts.provision("lab", specs=specs)
    assert report["success"] is True
    assert report["artifacts"][0]["status"] == "skipped"


def test_load_specs_payload_merge(tmp_path):
    config = tmp_path / "lab_artifacts.yaml"
    config.write_text(
        "version: 1\nscenarios:\n  base:\n    artifacts:\n      - name: a\n        url: https://e/a\n        dest: a\n"
    )
    payload = {
        "lab_artifacts": {
            "base": [
                {"name": "b", "url": "https://e/b", "dest": "b"},
            ],
            "extra": [{"name": "c", "url": "https://e/c", "dest": "c"}],
        }
    }
    specs = lab_artifacts.load_specs(config, payload)
    assert [item["name"] for item in _spec(specs, "base")] == ["b"]
    assert [item["name"] for item in _spec(specs, "extra")] == ["c"]
    assert lab_artifacts.has_spec("extra", config, payload) is True


def test_summarize():
    report = {"skipped": False, "root": "/tmp/x", "artifacts": [{"ok": True}], "error": ""}
    assert "1 artefact(s) ready" in lab_artifacts.summarize(report)


def test_archive_kind_autodetect():
    assert lab_artifacts._archive_kind({"url": "https://e/x.tar.gz", "dest": "images/x.tar.gz"}) == "tar"
    assert lab_artifacts._archive_kind({"url": "https://e/x.zip", "dest": "x.zip"}) == "zip"
    assert lab_artifacts._archive_kind({"url": "https://e/x.vdi", "dest": "x.vdi"}) == "none"
