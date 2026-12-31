import os
from pathlib import Path

from modules import reference_corpus

REPO = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git",
    "sessions",
    "env",
    "build",
    "dist",
    "node_modules",
    "__pycache__",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".yaml",
    ".yml",
    ".json",
    ".sh",
    ".txt",
    ".toml",
    ".cfg",
    ".ini",
}
MAX_SCAN_BYTES = 2 * 1024 * 1024


def _denylist() -> list[str]:
    raw = os.environ.get("LAZYOWN_REFERENCE_DENYLIST", "").strip()
    path = Path(raw) if raw else None
    if path is None:
        root = reference_corpus.reference_root()
        if root:
            path = root / "labels" / "denylist.txt"
    if not path or not path.is_file():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _tracked_paths() -> list[Path] | None:
    try:
        from core.safe_exec import safe_run_argv

        proc = safe_run_argv(["git", "-C", str(REPO), "ls-files"], capture_output=True, timeout=30)
        if proc.returncode != 0:
            return None
        return [REPO / line for line in proc.stdout.splitlines() if line.strip()]
    except Exception:
        return None


def _all_paths() -> list[Path]:
    tracked = _tracked_paths()
    if tracked is not None:
        return tracked
    return [
        path
        for path in REPO.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and not any(part in SKIP_DIRS for part in path.relative_to(REPO).parts[:-1])
    ]


def _tracked_candidates():
    for path in _all_paths():
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                continue
        except OSError:
            continue
        yield path


def test_no_denylisted_identifiers_in_repo(monkeypatch):
    denylist_path = REPO / "tests" / "fixtures" / "reference_denylist.txt"
    monkeypatch.setenv("LAZYOWN_REFERENCE_DENYLIST", str(denylist_path))
    tokens = _denylist()
    assert tokens
    offenders = []
    for path in _tracked_candidates():
        if path == denylist_path:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        for token in tokens:
            if token.lower() in text:
                offenders.append(f"{path.relative_to(REPO)}: {token}")
    assert not offenders, "\n".join(offenders[:20])


def test_corpus_root_is_outside_or_disposable(tmp_path, monkeypatch):
    monkeypatch.delenv("LAZYOWN_REFERENCE_CORPUS", raising=False)
    monkeypatch.setattr(reference_corpus, "reference_corpus_config", lambda: {"enabled": True, "root": ""})
    monkeypatch.setattr(reference_corpus, "gym_install_path", lambda: REPO / "sessions" / "gym-storage")
    root = reference_corpus.reference_root()
    assert root is not None
    assert root == REPO / "sessions" / "gym-storage" / "reference-corpus"
    assert "sessions" in root.parts


def test_no_corpus_data_files_tracked():
    forbidden = {".ndjson", ".pcap", ".pcapng", ".evtx"}
    offenders = [
        str(path.relative_to(REPO)) for path in _all_paths() if path.is_file() and path.suffix.lower() in forbidden
    ]
    assert not offenders, offenders
