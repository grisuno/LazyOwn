#!/usr/bin/env python3
"""Coverage ratchet: the CI coverage floor only ever moves up.

``.coverage-floor`` holds the minimum total coverage percentage CI
enforces (``pytest --cov-fail-under``). Two modes:

- ``--print`` (default): print the floor so the workflow can consume it.
- ``--update``: read the coverage total from ``coverage.json`` (create it
  with ``pytest ... --cov-report=json:coverage.json``) and raise the floor
  to the measured value rounded DOWN. The floor never decreases: erosion
  is exactly what this ratchet exists to prevent.

Exit code 0 on success, 1 when the floor file is missing or malformed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLOOR_FILE = ROOT / ".coverage-floor"
COVERAGE_JSON = ROOT / "coverage.json"


def read_floor() -> int:
    """Return the persisted floor percentage.

    Raises:
        ValueError: When the file is missing or not an integer.
    """
    try:
        return int(FLOOR_FILE.read_text().strip())
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read floor from {FLOOR_FILE}: {exc}") from exc


def measured_total() -> int:
    """Return the measured coverage total (floored) from coverage.json.

    Raises:
        ValueError: When the report is missing or has no total.
    """
    try:
        data = json.loads(COVERAGE_JSON.read_text())
        return int(float(data["totals"]["percent_covered"]))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"cannot read coverage total from {COVERAGE_JSON}: {exc}") from exc


def update_floor() -> int:
    """Raise the floor to the measured total and return the new floor."""
    current = read_floor()
    measured = measured_total()
    new_floor = max(current, measured)
    FLOOR_FILE.write_text(f"{new_floor}\n")
    return new_floor


def main(argv: list[str]) -> int:
    """Dispatch one ratchet invocation."""
    try:
        if "--update" in argv:
            floor = update_floor()
            print(f"coverage floor raised/kept at {floor}")
        else:
            print(read_floor())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
