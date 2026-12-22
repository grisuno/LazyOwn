"""Metasploitable 2 gym catalogue loader and matrix validator.

The index playbook names every lab vector, its exploit YAML and its
chain. This module validates the three stay in sync so the operator
never discovers a broken lab path mid-engagement.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from modules import gym_catalog
from modules.gym_catalog import ID_RE, MAX_INDEX_BYTES, REQUIRED

log = logging.getLogger("metasploitable_gym")

BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_PATH = BASE_DIR / "playbooks" / "gym_metasploitable.yaml"
EXPLOITS_DIR = BASE_DIR / "exploits"
CHAINS_DIR = BASE_DIR / "chains"


def load_index(path: Path | str = INDEX_PATH) -> dict:
    """Load the gym index, returning an empty mapping on failure."""
    return gym_catalog.load_index(path, MAX_INDEX_BYTES, log)


def vulnerabilities(path: Path | str = INDEX_PATH) -> list[dict]:
    """Return every indexed lab vector."""
    return gym_catalog.vulnerabilities(path, MAX_INDEX_BYTES, log)


def get(vuln_id: str, path: Path | str = INDEX_PATH) -> dict | None:
    """Return one lab vector by id, or None."""
    return gym_catalog.get(vuln_id, path, MAX_INDEX_BYTES, log)


def chain_for(vuln_id: str, path: Path | str = INDEX_PATH):
    """Return the resolved chain for one lab vector, or None."""
    return gym_catalog.chain_for(vuln_id, path, CHAINS_DIR, MAX_INDEX_BYTES, log)


def exploit_for(vuln_id: str, path: Path | str = INDEX_PATH):
    """Return the exploit spec for one lab vector, or None."""
    return gym_catalog.exploit_for(vuln_id, path, EXPLOITS_DIR, MAX_INDEX_BYTES, log)


def validate_matrix(path: Path | str = INDEX_PATH) -> list[str]:
    """Validate the index, exploit files and chains as one matrix."""
    return gym_catalog.validate_matrix(
        path,
        EXPLOITS_DIR,
        CHAINS_DIR,
        MAX_INDEX_BYTES,
        log,
        ID_RE,
        REQUIRED,
        duplicate_prefix=False,
    )


def summary(path: Path | str = INDEX_PATH) -> dict[str, Any]:
    """Return counts by severity and service for operators."""
    return gym_catalog.summary(
        path,
        EXPLOITS_DIR,
        CHAINS_DIR,
        MAX_INDEX_BYTES,
        log,
        ID_RE,
        REQUIRED,
        duplicate_prefix=False,
    )


def main() -> None:
    """CLI: list | validate | info | chain."""
    parser = argparse.ArgumentParser(description="Metasploitable 2 gym catalogue")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("validate")
    sub.add_parser("summary")
    p_info = sub.add_parser("info")
    p_info.add_argument("vuln")
    p_chain = sub.add_parser("chain")
    p_chain.add_argument("vuln")
    args = parser.parse_args()
    if args.cmd in ("list", "summary"):
        print(json.dumps(summary(), indent=2))
        return
    if args.cmd == "validate":
        errors = validate_matrix()
        print("OK" if not errors else "\n".join(errors))
        raise SystemExit(0 if not errors else 1)
    if args.cmd == "info":
        item = get(args.vuln)
        print(json.dumps(item or {"error": "not found"}, indent=2))
        return
    if args.cmd == "chain":
        chain = chain_for(args.vuln)
        if chain is None:
            print(json.dumps({"error": "not found"}, indent=2))
            raise SystemExit(1)
        from modules.chain_registry import chain_preview_lines

        for line in chain_preview_lines(chain):
            print(line)
        return
    parser.print_help()


__all__ = [
    "INDEX_PATH",
    "chain_for",
    "exploit_for",
    "get",
    "load_index",
    "summary",
    "validate_matrix",
    "vulnerabilities",
]


if __name__ == "__main__":
    main()
