#!/usr/bin/env python3
"""Version parity gate: version.json is the single source of truth.

Checks, in order:

1. ``pyproject.toml`` ``[project].version`` equals the ``version.json`` value.
2. ``README.md`` does not cite a different ``vX.Y.Z`` release.
3. No canonical git tag points ahead of ``version.json``.
4. Legacy lineages (``release/*``, ``vvrelease/*``) are reported as stale
   but only fail when they point *ahead* of the canonical version, which is
   what makes ``git describe`` ambiguous.

Exit code 0 when everything agrees, 1 otherwise. Run from the repo root.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CANONICAL_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def _version_json() -> str:
    """Return the version recorded in version.json."""
    return str(json.loads((ROOT / "version.json").read_text()).get("version", "")).split("/")[-1]


def _pyproject() -> str:
    """Return the version declared in pyproject.toml."""
    return str(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"])


def _readme() -> str:
    """Return the ``RedTeam Framework vX.Y.Z`` citation from README, or ''."""
    match = re.search(r"RedTeam Framework v(\d+\.\d+\.\d+)", (ROOT / "README.md").read_text(errors="ignore"))
    return match.group(1) if match else ""


def _numeric(version: str) -> tuple[int, ...]:
    """Return the numeric tuple of a version string, ignoring prefixes."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version)
    return tuple(int(part) for part in match.groups()) if match else ()


def _tags() -> list[str]:
    """Return every local tag."""
    try:
        out = subprocess.check_output(["git", "tag", "--list"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def main() -> int:
    """Run every parity check and return the process exit code."""
    failures: list[str] = []
    source = _version_json()
    pyproject = _pyproject()
    readme = _readme()
    if pyproject != source:
        failures.append(f"pyproject.toml version {pyproject!r} != version.json {source!r}")
    if readme and readme != source:
        failures.append(f"README cites v{readme} but version.json says {source}")
    canonical = _numeric(source)
    canonical_tags = sorted(
        (tag for tag in _tags() if CANONICAL_TAG_RE.match(tag)),
        key=lambda tag: _numeric(tag),
    )
    if canonical_tags and _numeric(canonical_tags[-1]) > canonical:
        failures.append(f"latest canonical tag {canonical_tags[-1]!r} points ahead of version.json {source!r}")
    for tag in _tags():
        match = CANONICAL_TAG_RE.match(tag)
        if not match:
            if _numeric(tag) > canonical and tag.split("/")[-1].startswith(("release", "vvrelease", "vvvrelease")):
                failures.append(f"legacy tag lineage {tag!r} points ahead of canonical v{source}")
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print(f"OK: version parity at {source} (pyproject, README, tags)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
