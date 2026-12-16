"""ADB client surface: validated endpoint/serial plus the client env.

ADB is the Android Debug Bridge; the loop and the CLI drive a device or
emulator through the adb client. The endpoint and serial are operator
input (payload ``adb_endpoint`` / ``adb_serial``), so they are validated
once here: the endpoint is an exact IP literal with a port, the serial a
printable token. The environment maps them to what the adb client reads
(``ADB_SERVER_SOCKET``, ``ANDROID_SERIAL``), so every subprocess shares
the same view, and argv is always a list, never a shell string.
"""

from __future__ import annotations

import ipaddress

DEFAULT_ADB_PORT = 5037
ADB_SERVER_SOCKET = "ADB_SERVER_SOCKET"
ANDROID_SERIAL = "ANDROID_SERIAL"
MAX_SERIAL_LEN = 128
_SERIAL_PUNCTUATION = frozenset("._-:")


def parse_endpoint(raw: str) -> tuple[str, int]:
    """Parse one exact ``ip:port`` ADB server endpoint.

    Args:
        raw: Endpoint text; the host must be an IP literal, never a
            hostname or CIDR.

    Returns:
        ``(host, port)`` tuple.

    Raises:
        ValueError: When the endpoint is empty, not ``ip:port``, carries
            a non-IP host or an out-of-range port.
    """
    text = str(raw or "").strip()
    if not text:
        raise ValueError("no ADB endpoint configured")
    host, _, port_text = text.rpartition(":")
    if not host or not port_text.isdigit():
        raise ValueError(f"ADB endpoint {text!r} is not ip:port")
    host = host.strip("[]")
    try:
        ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(f"ADB endpoint {text!r} must be an IP literal") from exc
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError(f"ADB endpoint {text!r} has an invalid port")
    return host, port


def valid_serial(serial: str) -> bool:
    """Return whether a value is a safe, non-empty ADB device serial.

    Serials are printable tokens (``emulator-5554``, ``192.168.1.50:5555``
    or a USB serial); whitespace and control characters are rejected
    because the device selection compares the exact value.

    Args:
        serial: Candidate serial.

    Returns:
        True for a bounded alphanumeric token.
    """
    value = str(serial or "")
    if not value or len(value) > MAX_SERIAL_LEN:
        return False
    return all(ch.isalnum() or ch in _SERIAL_PUNCTUATION for ch in value)


def client_env(endpoint: str = "", serial: str = "", base: dict | None = None) -> dict:
    """Return the environment the adb client reads for this task.

    Args:
        endpoint: ADB server ``ip:port``; empty keeps the client default.
        serial: Pinned device serial; empty leaves the choice to adb.
        base: Base environment copied into the result.

    Returns:
        Environment mapping with ``ADB_SERVER_SOCKET`` and, when pinned,
        ``ANDROID_SERIAL``.

    Raises:
        ValueError: For an invalid endpoint or serial.
    """
    env = dict(base or {})
    if str(endpoint or "").strip():
        host, port = parse_endpoint(endpoint)
        env[ADB_SERVER_SOCKET] = f"tcp:{host}:{port}"
    if serial:
        if not valid_serial(serial):
            raise ValueError(f"invalid ADB serial: {serial!r}")
        env[ANDROID_SERIAL] = str(serial)
    return env


def adb_argv(*args: str, serial: str = "") -> list[str]:
    """Return one adb client command as an argv list.

    Args:
        *args: adb subcommand and its arguments; empty tokens drop.
        serial: Optional device serial inserted as ``-s <serial>``.

    Returns:
        Argv list starting with ``adb``.

    Raises:
        ValueError: For an invalid serial.
    """
    argv = ["adb"]
    if serial:
        if not valid_serial(serial):
            raise ValueError(f"invalid ADB serial: {serial!r}")
        argv.extend(["-s", str(serial)])
    return argv + [str(arg) for arg in args if str(arg)]
