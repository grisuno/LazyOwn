"""AD lab gym catalogue (Docker Samba DC): index, exploits, chains.

Mirrors :mod:`modules.metasploitable_gym` for the ``ad-lab`` scenario: a
single disposable Samba Active Directory DC container (fast to start,
destroyed with ``lab stop ad-lab``). The catalogue binds the
``playbooks/gym_ad_lab.yaml`` index to per-vector exploit specs and
chains so ``gym start`` can auto-launch the golden path.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from modules import gym_catalog
from modules.gym_catalog import ID_RE, MAX_INDEX_BYTES, REQUIRED

log = logging.getLogger("ad_gym")

BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_PATH = BASE_DIR / "playbooks" / "gym_ad_lab.yaml"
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
        duplicate_prefix=True,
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
        duplicate_prefix=True,
    )


def readiness() -> dict[str, Any]:
    """Report whether the AD lab container is attackable right now.

    Returns:
        Mapping with ``scenario``, ``container``, ``running`` and
        ``ip`` (empty when Docker is unavailable).
    """
    from modules import lab_runtime

    running = lab_runtime.container_ip(lab_runtime.container_name("ad-lab")) if lab_runtime.docker_available() else ""
    return {
        "scenario": "ad-lab",
        "container": lab_runtime.container_name("ad-lab"),
        "running": bool(running),
        "ip": running,
        "start_hint": "lab start ad-lab",
        "stop_hint": "lab stop ad-lab",
    }


def main() -> None:
    """CLI: list | validate | summary | readiness."""
    import argparse
    import json

    parser = argparse.ArgumentParser(description="AD lab gym catalogue")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("validate")
    sub.add_parser("summary")
    sub.add_parser("readiness")
    args = parser.parse_args()
    if args.cmd in ("list", "summary"):
        print(json.dumps(summary(), indent=2))
        return
    if args.cmd == "validate":
        errors = validate_matrix()
        print("OK" if not errors else "\n".join(errors))
        raise SystemExit(0 if not errors else 1)
    if args.cmd == "readiness":
        print(json.dumps(readiness(), indent=2))
        return
    parser.print_help()


if __name__ == "__main__":
    main()
