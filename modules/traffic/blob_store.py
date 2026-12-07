"""Content-addressed blob storage for captured bodies.

Small bodies stay inline so a record is self-contained; large bodies spill to a
two-level directory keyed by SHA-256. Every read re-verifies the digest and the
length, so a truncated or tampered file fails closed instead of returning
plausible bytes.
"""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from pathlib import Path

INLINE_LIMIT = 256 * 1024
PREVIEW_BYTES = 8 * 1024


class BlobIntegrityError(Exception):
    """Raised when a stored body does not match its digest or length."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class BlobStore:
    """Store and retrieve bodies by SHA-256.

    Attributes:
        root: Directory holding spilled bodies.
    """

    def __init__(self, root: str | Path) -> None:
        """Bind the store to a root directory.

        Args:
            root: Base directory; created lazily on the first spill.
        """
        self.root = Path(root)

    def _path_for(self, sha256: str) -> Path:
        safe = str(sha256 or "").strip().lower()
        if len(safe) != 64 or any(ch not in "0123456789abcdef" for ch in safe):
            raise BlobIntegrityError("invalid sha256")
        return self.root / safe[:2] / f"{safe}.bin"

    def put(self, data: bytes | str) -> dict:
        """Store one body and return its reference.

        Args:
            data: Raw bytes or text.

        Returns:
            Reference with ``sha256``, ``size``, ``preview`` and either
            ``inline`` (base64) or ``path`` (relative).
        """
        body = data.encode("utf-8") if isinstance(data, str) else bytes(data or b"")
        sha = _digest(body)
        preview = body[:PREVIEW_BYTES].decode("utf-8", "replace")
        if len(body) <= INLINE_LIMIT:
            return {
                "sha256": sha,
                "size": len(body),
                "inline": base64.b64encode(body).decode("ascii"),
                "preview": preview,
            }
        path = self._path_for(sha)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            handle = tempfile.NamedTemporaryFile(dir=str(path.parent), delete=False)
            try:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()
                os.replace(handle.name, path)
            except OSError:
                try:
                    os.unlink(handle.name)
                except OSError:
                    pass
                raise
        return {
            "sha256": sha,
            "size": len(body),
            "path": str(path.relative_to(self.root)),
            "preview": preview,
        }

    def get(self, ref: dict | str) -> bytes:
        """Return the body for a reference, verifying digest and length.

        Args:
            ref: A reference produced by :meth:`put`, or a sha256 string.

        Returns:
            The raw body.

        Raises:
            BlobIntegrityError: When the digest or length does not match.
            FileNotFoundError: When a spilled body is absent.
        """
        reference = ref if isinstance(ref, dict) else {"sha256": str(ref)}
        expected = str(reference.get("sha256", "") or "").strip().lower()
        size = int(reference.get("size", -1) or -1)
        if "inline" in reference and reference.get("inline") is not None:
            body = base64.b64decode(str(reference["inline"]).encode("ascii"))
        else:
            path = self._path_for(expected)
            body = path.read_bytes()
        if expected and _digest(body) != expected:
            raise BlobIntegrityError("sha256 mismatch")
        if size >= 0 and len(body) != size:
            raise BlobIntegrityError("length mismatch")
        return body

    def preview(self, ref: dict | str, limit: int = PREVIEW_BYTES) -> str:
        """Return a bounded text preview from a reference.

        Args:
            ref: A reference produced by :meth:`put`.
            limit: Maximum preview bytes.

        Returns:
            The first ``limit`` bytes decoded as UTF-8 with replacement.
        """
        if isinstance(ref, dict) and ref.get("preview"):
            text = str(ref["preview"])
            return text[: max(0, int(limit))]
        return self.get(ref)[: max(0, int(limit))].decode("utf-8", "replace")

    def delete(self, sha256: str) -> bool:
        """Remove a spilled body.

        Args:
            sha256: Digest to delete.

        Returns:
            True when a file was removed.
        """
        try:
            path = self._path_for(sha256)
        except BlobIntegrityError:
            return False
        try:
            path.unlink()
            return True
        except OSError:
            return False
