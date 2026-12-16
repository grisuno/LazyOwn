"""Mutation runner for the loop discovery-coverage gate contract.

Each mutant attacks one guarantee: a host token is normalized before it is
stored (scheme, path, port, brackets) and a URL surface can supply the host.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "scheme_not_stripped": {
        "file": "modules/loop/discovery_gate.py",
        "description": "Keep the URL scheme when normalizing a host",
        "old": '    if host.startswith(("http://", "https://")):',
        "new": "    if False:",
        "expected": "test_host_normalization_strips_scheme_path_and_port must fail",
    },
    "path_not_stripped": {
        "file": "modules/loop/discovery_gate.py",
        "description": "Keep the path when normalizing a host",
        "old": '        if char in "/?#":',
        "new": "        if False:",
        "expected": "test_host_normalization_strips_scheme_path_and_port must fail",
    },
    "port_not_stripped": {
        "file": "modules/loop/discovery_gate.py",
        "description": "Keep the port when normalizing a host",
        "old": '    if host.count(":") == 1:\n        host = host.split(":", 1)[0]',
        "new": '    if False:\n        host = host.split(":", 1)[0]',
        "expected": "test_host_normalization_strips_scheme_path_and_port must fail",
    },
    "brackets_not_stripped": {
        "file": "modules/loop/discovery_gate.py",
        "description": "Keep IPv6 brackets when normalizing a host",
        "old": '        return host[1 : host.index("]")]',
        "new": "        return host",
        "expected": "test_host_normalization_strips_scheme_path_and_port must fail",
    },
    "surface_fallback_dropped": {
        "file": "modules/loop/discovery_gate.py",
        "description": "Refuse a record whose host must come from the surface",
        "old": "    clean = _clean_host(host) or _clean_host(surface)",
        "new": "    clean = _clean_host(host)",
        "expected": "test_record_derives_the_host_from_a_url_surface must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_discovery_gate.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
