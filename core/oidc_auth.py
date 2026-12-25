"""Offline OIDC RS256 token verification and mTLS certificate pinning.

No network calls: callers supply the JWKS document and the expected issuer
and audience. Verification is fail-closed (algorithm, key id, signature,
issuer, audience, expiry and not-before all required).
"""

from __future__ import annotations

import base64
import datetime
import json
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


class OidcAuthError(ValueError):
    """Raised when an OIDC token or mTLS certificate is invalid."""


def _b64url_decode(value: str) -> bytes:
    padding_len = (-len(value)) % 4
    return base64.urlsafe_b64decode(value + "=" * padding_len)


def _rsa_key_from_jwk(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        raise OidcAuthError("unsupported JWK key type")
    try:
        n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
        e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
        return rsa.RSAPublicNumbers(e, n).public_key()
    except Exception as exc:
        raise OidcAuthError(f"invalid RSA JWK: {exc}") from exc


def verify_rs256(
    token: str,
    jwks: dict[str, Any],
    issuer: str,
    audience: str,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify a compact RS256 JWT against a JWKS document and return claims.

    Args:
        token: Compact JWT string.
        jwks: JWKS document with ``keys`` list.
        issuer: Required ``iss`` claim.
        audience: Required ``aud`` claim (string or list membership).
        now: Optional Unix time override for expiry tests.

    Returns:
        Decoded claims mapping.

    Raises:
        OidcAuthError: On malformed token, unknown key, bad signature or
            failed standard claim validation.
    """
    parts = str(token or "").split(".")
    if len(parts) != 3:
        raise OidcAuthError("malformed JWT")
    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except (ValueError, json.JSONDecodeError) as exc:
        raise OidcAuthError("malformed JWT JSON") from exc
    if header.get("alg") != "RS256":
        raise OidcAuthError("unsupported JWT algorithm")
    keys = jwks.get("keys", []) if isinstance(jwks, dict) else []
    kid = header.get("kid")
    candidates = [key for key in keys if isinstance(key, dict) and (not kid or key.get("kid") == kid)]
    if not candidates:
        raise OidcAuthError("no matching JWKS key")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    try:
        signature = _b64url_decode(parts[2])
    except Exception as exc:
        raise OidcAuthError("malformed JWT signature") from exc
    verified = False
    for jwk in candidates:
        try:
            _rsa_key_from_jwk(jwk).verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            verified = True
            break
        except (InvalidSignature, OidcAuthError):
            continue
    if not verified:
        raise OidcAuthError("invalid JWT signature")
    if claims.get("iss") != issuer:
        raise OidcAuthError("issuer mismatch")
    aud = claims.get("aud")
    if isinstance(aud, list):
        if audience not in aud:
            raise OidcAuthError("audience mismatch")
    elif aud != audience:
        raise OidcAuthError("audience mismatch")
    moment = now if now is not None else datetime.datetime.now(datetime.UTC).timestamp()
    if "exp" not in claims or float(claims["exp"]) <= moment:
        raise OidcAuthError("token expired")
    if "nbf" in claims and float(claims["nbf"]) > moment:
        raise OidcAuthError("token not yet valid")
    return claims


def cert_fingerprint(cert_pem: bytes | str) -> str:
    """Return the SHA-256 fingerprint of a PEM X.509 certificate."""
    raw = cert_pem.encode("utf-8") if isinstance(cert_pem, str) else bytes(cert_pem)
    try:
        cert = x509.load_pem_x509_certificate(raw)
    except Exception as exc:
        raise OidcAuthError(f"invalid PEM certificate: {exc}") from exc
    return cert.fingerprint(hashes.SHA256()).hex()


def mtls_allowed(cert_pem: bytes | str, allowed_fingerprints: set[str] | frozenset[str]) -> bool:
    """Return True only when the certificate SHA-256 pin is allowlisted."""
    try:
        return cert_fingerprint(cert_pem) in {value.lower().replace(":", "") for value in allowed_fingerprints}
    except OidcAuthError:
        return False


__all__ = ["OidcAuthError", "verify_rs256", "cert_fingerprint", "mtls_allowed"]
