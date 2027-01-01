"""OIDC RS256/mTLS auth helpers and signed policy-as-code scope."""

from __future__ import annotations

import base64
import datetime
import json

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from core.oidc_auth import OidcAuthError, cert_fingerprint, mtls_allowed, verify_rs256
from core.signed_scope import apply_signed_scope, public_key_bytes, sign_scope, verify_scope


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwk_and_token():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": "k1",
        "n": _b64(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": _b64(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }
    now = datetime.datetime.now(datetime.UTC).timestamp()
    header = _b64(json.dumps({"alg": "RS256", "kid": "k1", "typ": "JWT"}).encode())
    claims = {"iss": "https://issuer", "aud": "lazyown", "exp": now + 300, "sub": "operator"}
    body = _b64(json.dumps(claims).encode())
    signature = key.sign(f"{header}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return jwk, f"{header}.{body}.{_b64(signature)}", now


def test_oidc_rs256_verifies_and_rejects_bad_claims():
    jwk, token, now = _jwk_and_token()
    claims = verify_rs256(token, {"keys": [jwk]}, "https://issuer", "lazyown", now=now)
    assert claims["sub"] == "operator"
    with pytest.raises(OidcAuthError):
        verify_rs256(token, {"keys": [jwk]}, "https://issuer", "other", now=now)
    with pytest.raises(OidcAuthError):
        verify_rs256(token, {"keys": [jwk]}, "https://issuer", "lazyown", now=now + 600)


def test_mtls_certificate_pin():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "operator")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1))
        .not_valid_after(datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    assert mtls_allowed(pem, {cert_fingerprint(pem)}) is True
    assert mtls_allowed(pem, {"00" * 32}) is False


def _pin(key) -> str:
    import base64
    return base64.b64encode(public_key_bytes(private_key=key)).decode("ascii")


def test_signed_scope_roundtrip_and_tamper_fail_closed():
    key = Ed25519PrivateKey.generate()
    pin = _pin(key)
    document = sign_scope(
        {"scope": ["10.0.0.0/8"], "scope_deny": ["10.0.0.99"], "scope_enforcement": "enforce"},
        key,
    )
    assert verify_scope(document, public_key_bytes(private_key=key))["scope"] == ["10.0.0.0/8"]
    effective = apply_signed_scope({"signed_scope": document, "scope_public_key": pin, "scope": ["1.2.3.4"]})
    assert effective["scope"] == ["10.0.0.0/8"]
    missing_pin = apply_signed_scope({"signed_scope": document, "scope": ["1.2.3.4"]})
    assert missing_pin["signed_scope_invalid"] is True and missing_pin["scope"] == []
    tampered = json.loads(json.dumps(document))
    tampered["payload"]["scope"] = ["0.0.0.0/0"]
    assert verify_scope(tampered, public_key_bytes(private_key=key)) is None
    failed = apply_signed_scope({"signed_scope": tampered, "scope_public_key": pin, "scope": ["1.2.3.4"]})
    assert failed["scope_enforcement"] == "enforce"
    assert failed["scope"] == []


def test_signed_scope_version_replay_rejected():
    key = Ed25519PrivateKey.generate()
    pin_bytes = public_key_bytes(private_key=key)
    first = sign_scope({"scope": ["10.0.0.0/8"], "scope_enforcement": "enforce"}, key, version=1)
    other_same_version = sign_scope({"scope": ["10.0.0.0/8"], "scope_enforcement": "enforce", "operator": "x"}, key, version=1)
    newer = sign_scope({"scope": ["10.0.0.0/8"], "scope_enforcement": "enforce"}, key, version=2)
    assert verify_scope(first, pin_bytes) is not None
    assert verify_scope(first, pin_bytes) is not None
    assert verify_scope(other_same_version, pin_bytes) is None
    assert verify_scope(newer, pin_bytes) is not None
    assert verify_scope(first, pin_bytes) is None


def test_build_scope_authorizer_honours_signed_scope():
    from core.command_scope import build_scope_authorizer

    key = Ed25519PrivateKey.generate()
    pin = _pin(key)
    document = sign_scope({"scope": ["10.0.0.0/8"], "scope_enforcement": "enforce"}, key)
    authorize = build_scope_authorizer({"signed_scope": document, "scope_public_key": pin, "scope": ["0.0.0.0/0"]})
    assert authorize("nmap 10.0.0.5") == ""
    assert "not authorized" in authorize("nmap 192.0.2.9")
    tampered = json.loads(json.dumps(document))
    tampered["payload"]["scope"] = ["0.0.0.0/0"]
    denied = build_scope_authorizer({"signed_scope": tampered, "scope_public_key": pin})
    assert denied("nmap 10.0.0.5") != ""
