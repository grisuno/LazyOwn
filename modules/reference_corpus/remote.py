"""Remote reference-corpus fetching and checksum verification.

Downloads are always pattern-scoped (a full dataset pull is refused) and
gated repositories are reported with the authentication step instead of a
traceback. The repository id and include patterns are operator input,
never constants in this repository.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from modules.reference_corpus.config import reference_root
from modules.reference_corpus.ingestion import ingest, iter_raw_lines


def _snapshot_download():
    """Return the Hugging Face snapshot downloader.

    Raises:
        RuntimeError: When ``huggingface_hub`` is not installed.
    """
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError("huggingface_hub is not installed; pip install huggingface_hub") from exc
    return snapshot_download


def verify_checksums(root: Path) -> dict[str, int]:
    """Verify every SHA256SUMS manifest under a directory tree.

    Args:
        root: Directory that holds the downloaded files.

    Returns:
        Counters ``checked``, ``ok``, ``bad`` and ``missing``.
    """
    checked = ok = bad = missing = 0
    root_resolved = Path(root).resolve()
    for sums in Path(root).rglob("SHA256SUMS"):
        base = sums.parent
        for line in iter_raw_lines(sums):
            text = line.strip()
            if not text:
                continue
            digest, _, relative = text.partition(" ")
            digest = digest.lstrip("*")
            relative = relative.lstrip("*").strip()
            if not digest or not relative:
                continue
            path = base / relative
            if not path.is_file():
                path = Path(root) / relative
            if not path.is_file():
                missing += 1
                continue
            try:
                path.resolve().relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            checked += 1
            hasher = hashlib.sha256()
            try:
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        hasher.update(chunk)
            except OSError:
                missing += 1
                continue
            if hasher.hexdigest().lower() == digest.lower():
                ok += 1
            else:
                bad += 1
    return {"checked": checked, "ok": ok, "bad": bad, "missing": missing}


def fetch_remote(
    repo: str,
    includes: Sequence[str],
    root: Path | None = None,
    token: str = "",
    ingest_after: bool = False,
) -> dict[str, Any]:
    """Download selected remote files into ``<root>/raw``.

    The repository id and include patterns are operator input, never
    constants in this repository. A gated repository is reported with the
    authentication step instead of a traceback.

    Args:
        repo: Dataset repository id.
        includes: Allowed file patterns; empty refuses a full download.
        root: Corpus root; resolved when omitted.
        token: Optional access token (falls back to the hub's stored one).
        ingest_after: Run :func:`ingest` after a successful download.

    Returns:
        Mapping with ``ok``, ``gated``, ``error``, ``path`` and
        ``checksums`` keys.
    """
    target = Path(root) if root is not None else reference_root(create=True)
    if target is None:
        return {"ok": False, "gated": False, "error": "reference corpus is disabled", "root": ""}
    if not str(repo or "").strip():
        return {"ok": False, "gated": False, "error": "repository id is required", "root": str(target)}
    if not includes:
        return {
            "ok": False,
            "gated": False,
            "error": "at least one --include pattern is required to avoid a full download",
            "root": str(target),
        }
    raw = target / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "repo_id": str(repo),
        "repo_type": "dataset",
        "allow_patterns": list(includes),
        "local_dir": str(raw),
    }
    if token:
        kwargs["token"] = token
    try:
        downloader = _snapshot_download()
        path = downloader(**kwargs)
    except Exception as exc:
        text = str(exc)
        gated = type(exc).__name__ == "GatedRepoError"
        if gated and ("403" in text or "authorized list" in text.lower()):
            message = (
                "access not granted: authenticated, but the account is not authorised for this "
                "gated dataset; request access on its Hub page and retry"
            )
        elif gated:
            message = (
                "dataset is gated: accept its terms on the Hub and authenticate "
                "(hf auth login or export HF_TOKEN)"
            )
        else:
            message = text[:300]
        return {
            "ok": False,
            "gated": gated,
            "error": message,
            "root": str(target),
        }
    result: dict[str, Any] = {
        "ok": True,
        "gated": False,
        "error": "",
        "path": str(path),
        "root": str(target),
        "checksums": verify_checksums(raw),
    }
    if ingest_after:
        result["ingest"] = ingest(target).to_dict()
    return result
