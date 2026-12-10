import hashlib

from modules import reference_corpus


def _fake_snapshot(**kwargs):
    raw = kwargs["local_dir"]
    from pathlib import Path

    target = Path(raw) / "sub"
    target.mkdir(parents=True, exist_ok=True)
    data = b"telemetry"
    (target / "a.log").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    (target / "SHA256SUMS").write_text(f"{digest}  a.log\n")
    return str(raw)


def test_fetch_downloads_and_verifies(tmp_path, monkeypatch):
    monkeypatch.setattr(reference_corpus.remote, "_snapshot_download", lambda: _fake_snapshot)
    result = reference_corpus.fetch_remote("org/dataset", ["sub/*"], root=tmp_path / "corpus")
    assert result["ok"] is True
    assert result["checksums"] == {"checked": 1, "ok": 1, "bad": 0, "missing": 0}
    assert (tmp_path / "corpus" / "raw" / "sub" / "a.log").is_file()


def test_fetch_reports_gated(tmp_path, monkeypatch):
    class GatedRepoError(Exception):
        pass

    def _gated(**kwargs):
        raise GatedRepoError("401 restricted")

    monkeypatch.setattr(reference_corpus.remote, "_snapshot_download", lambda: _gated)
    result = reference_corpus.fetch_remote("org/dataset", ["sub/*"], root=tmp_path / "corpus")
    assert result["ok"] is False
    assert result["gated"] is True
    assert "authenticate" in result["error"]


def test_fetch_reports_missing_authorisation(tmp_path, monkeypatch):
    class GatedRepoError(Exception):
        pass

    def _gated(**kwargs):
        raise GatedRepoError("403 ... you are not in the authorized list")

    monkeypatch.setattr(reference_corpus.remote, "_snapshot_download", lambda: _gated)
    result = reference_corpus.fetch_remote("org/dataset", ["sub/*"], root=tmp_path / "corpus")
    assert result["ok"] is False
    assert result["gated"] is True
    assert "request access" in result["error"]
    assert "hf auth login" not in result["error"]


def test_fetch_requires_include(tmp_path, monkeypatch):
    monkeypatch.setattr(reference_corpus.remote, "_snapshot_download", lambda: _fake_snapshot)
    result = reference_corpus.fetch_remote("org/dataset", [], root=tmp_path / "corpus")
    assert result["ok"] is False
    assert "--include" in result["error"]


def test_fetch_requires_repo(tmp_path):
    result = reference_corpus.fetch_remote("", ["sub/*"], root=tmp_path / "corpus")
    assert result["ok"] is False
    assert "repository" in result["error"]


def test_verify_checksums_detects_bad(tmp_path):
    (tmp_path / "a.log").write_text("changed", encoding="utf-8")
    (tmp_path / "SHA256SUMS").write_text(f"{'0' * 64}  a.log\n", encoding="utf-8")
    result = reference_corpus.verify_checksums(tmp_path)
    assert result == {"checked": 1, "ok": 0, "bad": 1, "missing": 0}


def test_verify_checksums_ignores_paths_outside_root(tmp_path):
    import hashlib

    root = tmp_path / "corpus"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    digest = hashlib.sha256(outside.read_bytes()).hexdigest()
    (root / "SHA256SUMS").write_text(f"{digest} ../outside.txt\n", encoding="utf-8")
    counters = reference_corpus.verify_checksums(root)
    assert counters["checked"] == 0
