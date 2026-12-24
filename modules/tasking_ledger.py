"""Operator-signed tasking ledger for multi-operator attribution.

Entries form a SHA-256 hash chain and each entry is signed with the
operator's Ed25519 key. Verification fails closed on any missing,
reordered, tampered or unsigned entry.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

GENESIS = "0" * 64


def _canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _digest(data: dict) -> str:
    return hashlib.sha256(_canonical(data)).hexdigest()


@dataclass
class TaskingLedger:
    """Append-only signed tasking history stored as JSONL."""

    path: Path
    operator: str = "operator"

    def _entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def _last_hash(self) -> str:
        rows = self._entries()
        return str(rows[-1].get("hash", GENESIS)) if rows else GENESIS

    def append(self, private_key: Ed25519PrivateKey, command: str, target: str = "", task_id: str = "") -> dict:
        """Sign and append one tasking entry, returning the stored row."""
        body = {
            "seq": len(self._entries()),
            "ts": __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat(),
            "operator": self.operator,
            "task_id": task_id,
            "target": target,
            "command": command,
            "prev_hash": self._last_hash(),
        }
        signature = private_key.sign(_canonical(body))
        body["hash"] = _digest(body)
        body["signature"] = base64.b64encode(signature).decode("ascii")
        body["public_key"] = base64.b64encode(
            private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode("ascii")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(body, sort_keys=True) + "\n")
        return body

    def verify(self, public_key: Ed25519PublicKey | None = None) -> bool:
        """Verify hash chain and every signature (against public_key if given)."""
        expected_prev = GENESIS
        try:
            rows = self._entries()
            for index, row in enumerate(rows):
                if row.get("seq") != index or row.get("prev_hash") != expected_prev:
                    return False
                stored_hash = str(row.get("hash", ""))
                unsigned = {key: value for key, value in row.items() if key not in ("hash", "signature", "public_key")}
                if stored_hash != _digest(unsigned):
                    return False
                signer = public_key or Ed25519PublicKey.from_public_bytes(base64.b64decode(row["public_key"]))
                signer.verify(base64.b64decode(row["signature"]), _canonical(unsigned))
                expected_prev = stored_hash
            return True
        except (InvalidSignature, ValueError, KeyError, json.JSONDecodeError):
            return False


__all__ = ["TaskingLedger"]
