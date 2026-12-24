"""Passive JA3 measurement from real ClientHello bytes and profile delta."""

from __future__ import annotations

import ssl

from modules.c2_profile_engine import TlsProfile
from modules.ja3_measure import compare_profile, measure_record, parse_client_hello


def _client_hello() -> bytes:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    ssl_object = ctx.wrap_bio(incoming, outgoing, server_hostname="example.com")
    try:
        ssl_object.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return outgoing.read()


def test_measure_real_client_hello_ja3():
    record = _client_hello()
    hello = parse_client_hello(record)
    assert hello["ciphers"]
    result = measure_record(record)
    assert len(result["ja3_hash"]) == 32
    assert str(hello["version"]) in result["ja3_string"]


def test_compare_profile_publishes_delta():
    profile = TlsProfile(ja3_fingerprint_library="chrome_120", grease_extensions=False)
    result = compare_profile(_client_hello(), profile)
    assert result["measured_ja3_hash"] != result["configured_simulated_hash"]
    assert result["hash_match"] is False
    assert result["configured_library"] == "chrome_120"
    assert result["measured_cipher_count"] > 0
