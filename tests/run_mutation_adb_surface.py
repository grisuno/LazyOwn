"""Mutation runner for the ADB client surface.

Each mutant attacks one guarantee: the endpoint is an exact IP literal
with a real port, the serial is a bounded token, and the client env/argv
carry the pinned values.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "hostname_accepted": {
        "file": "modules/adb_surface.py",
        "description": "Accept a hostname as the ADB endpoint host",
        "old": '    except ValueError as exc:\n        raise ValueError(f"ADB endpoint {text!r} must be an IP literal") from exc',
        "new": "    except ValueError:\n        pass",
        "expected": "test_parse_endpoint_requires_ip_literal must fail",
    },
    "port_unchecked": {
        "file": "modules/adb_surface.py",
        "description": "Accept port zero",
        "old": "    if not 1 <= port <= 65535:",
        "new": "    if False:",
        "expected": "test_parse_endpoint_requires_ip_literal must fail",
    },
    "serial_unbounded": {
        "file": "modules/adb_surface.py",
        "description": "Accept an unbounded serial",
        "old": "    if not value or len(value) > MAX_SERIAL_LEN:",
        "new": "    if not value:",
        "expected": "test_valid_serial_is_a_bounded_token must fail",
    },
    "serial_chars_unchecked": {
        "file": "modules/adb_surface.py",
        "description": "Accept control characters in a serial",
        "old": "    return all(ch.isalnum() or ch in _SERIAL_PUNCTUATION for ch in value)",
        "new": "    return True",
        "expected": "test_valid_serial_is_a_bounded_token must fail",
    },
    "env_socket_dropped": {
        "file": "modules/adb_surface.py",
        "description": "Do not export the ADB server socket",
        "old": '        env[ADB_SERVER_SOCKET] = f"tcp:{host}:{port}"',
        "new": "        pass",
        "expected": "test_client_env_maps_endpoint_and_serial must fail",
    },
    "argv_serial_dropped": {
        "file": "modules/adb_surface.py",
        "description": "Do not pin the device serial in argv",
        "old": '        argv.extend(["-s", str(serial)])',
        "new": "        pass",
        "expected": "test_adb_argv_is_a_list_with_serial must fail",
    },
}

TEST_TARGETS = ["tests/test_adb_surface.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
