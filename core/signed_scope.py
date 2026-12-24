"""Ed25519-signed scope and policy-as-code documents.

The document payload carries ``scope``, ``scope_deny``, ``scope_enforcement``
and optional ``active_groups`` / ``allowed_tools``. Verification is
fail-closed: tampering, wrong key or malformed document returns None.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

_ALLOWED_KEYS = frozenset(
    {"scope", "scope_deny", "scope_enforcement", "active_groups", "allowed_tools", "operator", "version"}
)


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def public_key_bytes(private_key: Ed25519PrivateKey | None = None, public_key: Ed25519PublicKey | None = None) -> bytes:
    """Return raw 32-byte Ed25519 public key bytes."""
    key = public_key or private_key.public_key()  # type: ignore[union-attr]
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def sign_scope(payload: dict[str, Any], private_key: Ed25519PrivateKey, version: int = 1) -> dict[str, Any]:
    """Validate and sign a scope/policy payload into a transport document."""
    unknown = set(payload) - _ALLOWED_KEYS
    if unknown:
        raise ValueError(f"unknown scope policy keys: {sorted(unknown)}")
    body = {"version": int(version), **payload}
    signature = private_key.sign(_canonical(body))
    return {
        "payload": body,
        "signature": base64.b64encode(signature).decode("ascii"),
        "public_key": base64.b64encode(public_key_bytes(private_key)).decode("ascii"),
        "digest": hashlib.sha256(_canonical(body)).hexdigest(),
    }


def verify_scope(document: dict[str, Any], expected_public_key: bytes | None = None) -> dict[str, Any] | None:
    """Verify a signed document and return its payload, or None on failure."""
    if not isinstance(document, dict):
        return None
    try:
        payload = document.get("payload")
        if not isinstance(payload, dict) or set(payload) - _ALLOWED_KEYS:
            return None
        signature = base64.b64decode(str(document.get("signature", "")), validate=True)
        embedded = base64.b64decode(str(document.get("public_key", "")), validate=True)
        if expected_public_key is not None and embedded != bytes(expected_public_key):
            return None
        expected_digest = hashlib.sha256(_canonical(payload)).hexdigest()
        if document.get("digest") != expected_digest:
            return None
        Ed25519PublicKey.from_public_bytes(embedded).verify(signature, _canonical(payload))
        return payload
    except (InvalidSignature, ValueError, TypeError):
        return None


def apply_signed_scope(params: dict[str, Any] | None) -> dict[str, Any]:
    """Return effective scope params, replacing them with a verified signed document.

    When ``params["signed_scope"]`` is absent the original mapping is returned
    unchanged. When present it is verified with the optional
    ``scope_public_key`` hex/base64 pin; an invalid document yields an
    explicitly fail-closed empty scope with ``scope_enforcement=enforce``.
    """
    if not isinstance(params, dict):
        return {}
    document = params.get("signed_scope")
    if document is None:
        return params
    expected = params.get("scope_public_key")
    expected_bytes = None
    if expected:
        text = str(expected)
        try:
            expected_bytes = base64.b64decode(text)
        except Exception:
            try:
                expected_bytes = bytes.fromhex(text)
            except ValueError:
                return {"scope": [], "scope_deny": [], "scope_enforcement": "enforce", "signed_scope_invalid": True}
    payload = verify_scope(document, expected_bytes)
    if payload is None:
        return {"scope": [], "scope_deny": [], "scope_enforcement": "enforce", "signed_scope_invalid": True}
    effective = dict(params)
    for key in ("scope", "scope_deny", "scope_enforcement", "active_groups", "allowed_tools"):
        if key in payload:
            effective[key] = payload[key]
    return effective


__all__ = ["sign_scope", "verify_scope", "apply_signed_scope", "public_key_bytes"]
