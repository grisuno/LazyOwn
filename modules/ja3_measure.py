"""Passive TLS ClientHello measurement and honest JA3 delta reporting.

Unlike ``TlsProfile.get_ja3_hash`` (a configuration simulation), this module
parses the actual ClientHello emitted on the wire. Use it to publish the
delta between the configured browser library and the real client stack.
"""

from __future__ import annotations

import hashlib
import socket
from typing import Any

_TLS_HANDSHAKE_CLIENT_HELLO = 0x01
_TLS_RECORD_HANDSHAKE = 0x16
_GREASE_NIBBLES = {0x0A, 0x1A, 0x2A, 0x3A, 0x4A, 0x5A, 0x6A, 0x7A, 0x8A, 0x9A, 0xAA, 0xBA, 0xCA, 0xDA, 0xEA, 0xFA}


def _is_grease(value: int) -> bool:
    return (value >> 8) == (value & 0xFF) and (value & 0xF0) in _GREASE_NIBBLES


def parse_client_hello(record: bytes) -> dict[str, Any]:
    """Parse one TLS record containing a ClientHello into JA3 fields."""
    if len(record) < 9 or record[0] != _TLS_RECORD_HANDSHAKE:
        raise ValueError("not a TLS handshake record")
    pos = 5
    if record[pos] != _TLS_HANDSHAKE_CLIENT_HELLO:
        raise ValueError("not a ClientHello")
    pos += 4
    version = int.from_bytes(record[pos : pos + 2], "big")
    pos += 2 + 32
    session_len = record[pos]
    pos += 1 + session_len
    cipher_len = int.from_bytes(record[pos : pos + 2], "big")
    pos += 2
    ciphers = [int.from_bytes(record[i : i + 2], "big") for i in range(pos, pos + cipher_len, 2)]
    pos += cipher_len
    comp_len = record[pos]
    pos += 1 + comp_len
    extensions: list[int] = []
    curves: list[int] = []
    formats: list[int] = []
    if pos + 2 <= len(record):
        ext_len = int.from_bytes(record[pos : pos + 2], "big")
        pos += 2
        end = min(len(record), pos + ext_len)
        while pos + 4 <= end:
            ext_type = int.from_bytes(record[pos : pos + 2], "big")
            ext_size = int.from_bytes(record[pos + 2 : pos + 4], "big")
            pos += 4
            body = record[pos : pos + ext_size]
            pos += ext_size
            extensions.append(ext_type)
            if ext_type == 10 and len(body) >= 2:
                list_len = int.from_bytes(body[:2], "big")
                curves = [int.from_bytes(body[i : i + 2], "big") for i in range(2, min(len(body), 2 + list_len), 2)]
            elif ext_type == 11 and len(body) >= 1:
                formats = list(body[1 : 1 + body[0]])
    return {"version": version, "ciphers": ciphers, "extensions": extensions, "curves": curves, "formats": formats}


def ja3(hello: dict[str, Any]) -> dict[str, Any]:
    """Build the JA3 string and MD5 hash from parsed ClientHello fields."""
    ciphers = [str(value) for value in hello.get("ciphers", []) if not _is_grease(int(value))]
    extensions = [str(value) for value in hello.get("extensions", []) if not _is_grease(int(value))]
    curves = [str(value) for value in hello.get("curves", []) if not _is_grease(int(value))]
    formats = [str(value) for value in hello.get("formats", [])]
    raw = f"{hello.get('version', 0)},{'-'.join(ciphers)},{'-'.join(extensions)},{'-'.join(curves)},{'-'.join(formats)}"
    return {"ja3_string": raw, "ja3_hash": hashlib.md5(raw.encode(), usedforsecurity=False).hexdigest()}


def measure_record(record: bytes) -> dict[str, Any]:
    """Parse one raw ClientHello record and return JA3 with metadata."""
    hello = parse_client_hello(record)
    measured = ja3(hello)
    return {**hello, **measured, "record_length": len(record)}


def capture_once(port: int, bind: str = "127.0.0.1", timeout: float = 5.0) -> dict[str, Any]:
    """Accept one TCP client on bind:port and measure its ClientHello."""
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((bind, port))
    listener.listen(1)
    listener.settimeout(timeout)
    try:
        conn, _ = listener.accept()
        conn.settimeout(timeout)
        with conn:
            data = conn.recv(4096)
    finally:
        listener.close()
    return measure_record(data)


def compare_profile(record: bytes, profile: Any) -> dict[str, Any]:
    """Return measured JA3 plus the configured-vs-measured delta."""
    measured = measure_record(record)
    configured = profile.get_ja3_hash()
    configured_lib = getattr(profile, "ja3_fingerprint_library", "generic_tls")
    measured_ciphers = measured["ciphers"]
    return {
        "measured_ja3_hash": measured["ja3_hash"],
        "measured_ja3_string": measured["ja3_string"],
        "configured_library": configured_lib,
        "configured_simulated_hash": configured,
        "hash_match": bool(measured["ja3_hash"] == configured),
        "measured_cipher_count": len(measured_ciphers),
        "measured_extension_count": len(measured["extensions"]),
        "note": (
            "configured_simulated_hash is derived from profile names; "
            "hash_match is exact only for matching ID inventories"
        ),
    }


def measure_client_hello(record: bytes) -> dict[str, Any]:
    """Public helper for a captured record (alias of measure_record)."""
    return measure_record(record)


__all__ = ["parse_client_hello", "ja3", "measure_record", "measure_client_hello", "capture_once", "compare_profile"]
