"""Mutation runner for the code-mode scope gate.

Each mutant attacks one guarantee: URL hosts are inspected, literals
are deduped, loopback stays local, the operator endpoint is exempt, the
scope check fails closed, and only valid hosts count.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "url_hosts_dropped": {
        "file": "modules/loop/code_scope.py",
        "description": "Ignore hosts that only appear inside URLs",
        "old": "    candidates = [match.group(1) for match in _URL_HOST_RE.finditer(text)]",
        "new": "    candidates = []",
        "expected": "test_extract_hosts_finds_ipv4_and_url_hosts must fail",
    },
    "dedupe_disabled": {
        "file": "modules/loop/code_scope.py",
        "description": "Keep duplicate host literals",
        "old": "        if host in seen or not _is_valid_host(host):",
        "new": "        if not _is_valid_host(host):",
        "expected": "test_extract_hosts_finds_ipv4_and_url_hosts must fail",
    },
    "host_validation_opened": {
        "file": "modules/loop/code_scope.py",
        "description": "Accept any non-empty candidate as a host",
        "old": "        return bool(_HOSTNAME_RE.match(host))",
        "new": "        return True",
        "expected": "test_extract_hosts_ignores_junk_and_versions must fail",
    },
    "loopback_denied": {
        "file": "modules/loop/code_scope.py",
        "description": "Treat loopback as a scoped target",
        "old": "    return address.is_loopback or address.is_unspecified",
        "new": "    return False",
        "expected": "test_out_of_scope_hosts_allows_local_and_operator_endpoint must fail",
    },
    "operator_endpoint_ignored": {
        "file": "modules/loop/code_scope.py",
        "description": "Check the operator endpoint against target scope",
        "old": "            if _is_local(host) or host in allowed_extra:",
        "new": "            if _is_local(host):",
        "expected": "test_out_of_scope_hosts_allows_local_and_operator_endpoint must fail",
    },
    "fails_open": {
        "file": "modules/loop/code_scope.py",
        "description": "Let the script run when the scope check errors",
        "old": "    except Exception:\n        return [SCOPE_CHECK_ERROR_HOST]",
        "new": "    except Exception:\n        return []",
        "expected": "test_out_of_scope_hosts_fails_closed must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_code_scope.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
