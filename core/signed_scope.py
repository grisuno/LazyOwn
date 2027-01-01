"""Ed25519-signed scope and policy-as-code documents.

The document payload carries ``scope``, ``scope_deny``, ``scope_enforcement``
and optional ``active_groups`` / ``allowed_tools``. Verification is
fail-closed: tampering, wrong key, a missing pin or a replayed/rolled-back
version returns None.

A per-pin high-water mark is persisted under the sessions root (or
``LAZYOWN_SCOPE_VERSION_FILE``). The same document (same version and digest)
may be verified repeatedly, but a different document reusing a version or a
stale document whose version is below the high-water mark is rejected.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

_ALLOWED_KEYS = frozenset(
    {"scope", "scope_deny", "scope_enforcement", "active_groups", "allowed_tools", "operator", "version"}
)
_VERSION_FILE_ENV = "LAZYOWN_SCOPE_VERSION_FILE"
_VERSION_FILE_NAME = "scope_versions.json"


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def public_key_bytes(private_key: Ed25519PrivateKey | None = None, public_key: Ed25519PublicKey | None = None) -> bytes:
    """Return raw 32-byte Ed25519 public key bytes."""
    key = public_key or private_key.public_key()  # type: ignore[union-attr]
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _pin_key(public_key: bytes) -> str:
    return hashlib.sha256(bytes(public_key)).hexdigest()


def _version_store_path() -> Path:
    raw = str(os.environ.get(_VERSION_FILE_ENV, "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    sessions = str(os.environ.get("LAZYOWN_SESSIONS_DIR", "") or "").strip()
    base = Path(sessions).expanduser() if sessions else Path(__file__).resolve().parent.parent / "sessions"
    return base / _VERSION_FILE_NAME


def _read_version_state(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("scope version state must be an object")
    pins = data.get("pins", {})
    if not isinstance(pins, dict):
        raise ValueError("scope version state pins must be an object")
    out: dict[str, dict[str, Any]] = {}
    for key, entry in pins.items():
        if not isinstance(entry, dict):
            raise ValueError("scope version entry must be an object")
        version = int(entry.get("version", 0) or 0)
        digest = str(entry.get("digest", "") or "")
        if version < 1 or not digest:
            raise ValueError("scope version entry is invalid")
        out[str(key)] = {"version": version, "digest": digest}
    return out


def _write_version_state(path: Path, pins: dict[str, dict[str, Any]]) -> None:
    from core.atomic_store import write_text_atomic

    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps({"pins": pins}, ensure_ascii=False, sort_keys=True))


def _check_and_record_version(embedded: bytes, version: int, digest: str) -> bool:
    """Validate version/digest against the per-pin high-water and advance it."""
    from core.atomic_store import file_lock

    path = _version_store_path()
    key = _pin_key(embedded)
    try:
        with file_lock(path, timeout=5.0):
            try:
                pins = _read_version_state(path)
            except (OSError, ValueError, TypeError):
                return False
            existing = pins.get(key)
            if existing is not None:
                if version < int(existing["version"]):
                    return False
                if version == int(existing["version"]):
                    return str(existing["digest"]) == digest
            pins[key] = {"version": int(version), "digest": digest}
            _write_version_state(path, pins)
            return True
    except Exception:
        return False


def scope_version_floor(public_key: bytes) -> int:
    """Return the persisted high-water version for one public key pin, or 0."""
    from core.atomic_store import file_lock

    path = _version_store_path()
    key = _pin_key(bytes(public_key))
    try:
        with file_lock(path, timeout=5.0):
            pins = _read_version_state(path)
    except Exception:
        return 0
    entry = pins.get(key)
    return int(entry["version"]) if entry else 0


def sign_scope(payload: dict[str, Any], private_key: Ed25519PrivateKey, version: int = 1) -> dict[str, Any]:
    """Validate and sign a scope/policy payload into a transport document."""
    unknown = set(payload) - _ALLOWED_KEYS
    if unknown:
        raise ValueError(f"unknown scope policy keys: {sorted(unknown)}")
    resolved_version = int(version)
    if resolved_version < 1:
        raise ValueError("scope version must be a positive integer")
    body = dict(payload)
    body["version"] = resolved_version
    signature = private_key.sign(_canonical(body))
    return {
        "payload": body,
        "signature": base64.b64encode(signature).decode("ascii"),
        "public_key": base64.b64encode(public_key_bytes(private_key)).decode("ascii"),
        "digest": hashlib.sha256(_canonical(body)).hexdigest(),
    }


def verify_scope(
    document: dict[str, Any],
    expected_public_key: bytes | None = None,
    *,
    check_replay: bool = True,
) -> dict[str, Any] | None:
    """Verify a signed document and return its payload, or None on failure."""
    if not isinstance(document, dict):
        return None
    try:
        payload = document.get("payload")
        if not isinstance(payload, dict) or set(payload) - _ALLOWED_KEYS:
            return None
        version = int(payload.get("version", 0) or 0)
        if version < 1:
            return None
        signature = base64.b64decode(str(document.get("signature", "")), validate=True)
        embedded = base64.b64decode(str(document.get("public_key", "")), validate=True)
        if len(embedded) != 32:
            return None
        if expected_public_key is not None and embedded != bytes(expected_public_key):
            return None
        expected_digest = hashlib.sha256(_canonical(payload)).hexdigest()
        if document.get("digest") != expected_digest:
            return None
        Ed25519PublicKey.from_public_bytes(embedded).verify(signature, _canonical(payload))
    except (InvalidSignature, ValueError, TypeError):
        return None
    if check_replay and not _check_and_record_version(embedded, version, expected_digest):
        return None
    return payload


def record_signed_scope(document: dict[str, Any], expected_public_key: bytes | None = None) -> bool:
    """Verify and persist a newly issued signed scope version high-water mark."""
    payload = verify_scope(document, expected_public_key, check_replay=False)
    if payload is None:
        return False
    try:
        embedded = base64.b64decode(str(document.get("public_key", "")), validate=True)
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        version = int(payload.get("version", 0) or 0)
    except (ValueError, TypeError):
        return False
    return _check_and_record_version(embedded, version, digest)


def _parse_pin(raw: Any) -> bytes | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        data = base64.b64decode(text, validate=True)
    except Exception:
        try:
            data = bytes.fromhex(text)
        except ValueError:
            return None
    return data if len(data) == 32 else None


def apply_signed_scope(params: dict[str, Any] | None) -> dict[str, Any]:
    """Return effective scope params, replacing them with a verified signed document.

    When ``params["signed_scope"]`` is absent the original mapping is returned
    unchanged. When present, ``scope_public_key`` is mandatory: verification is
    pinned to that key and checks the version high-water mark. An invalid,
    unpinned, tampered or replayed document yields an explicitly fail-closed
    empty scope with ``scope_enforcement=enforce``.
    """
    if not isinstance(params, dict):
        return {}
    document = params.get("signed_scope")
    if document is None:
        return params
    fail_closed = {"scope": [], "scope_deny": [], "scope_enforcement": "enforce", "signed_scope_invalid": True}
    expected_bytes = _parse_pin(params.get("scope_public_key"))
    if expected_bytes is None:
        return fail_closed
    payload = verify_scope(document, expected_bytes)
    if payload is None:
        return fail_closed
    effective = dict(params)
    for key in ("scope", "scope_deny", "scope_enforcement", "active_groups", "allowed_tools"):
        if key in payload:
            effective[key] = payload[key]
    return effective


__all__ = [
    "sign_scope",
    "verify_scope",
    "apply_signed_scope",
    "public_key_bytes",
    "scope_version_floor",
    "record_signed_scope",
]
