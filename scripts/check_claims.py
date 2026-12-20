#!/usr/bin/env python3
"""Fail when a README capability claim has no linked evidence.

Usage:
    python scripts/check_claims.py [README.md ...] [--matrix docs/capability-matrix.md]

A claim line must carry a markdown link, a backticked path reference or a
``claim-ok`` waiver comment. The optional matrix check verifies every
backticked file reference still exists.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.claims import (  # noqa: E402
    PUBLIC_CLAIM_DOCS,
    check_matrix_contract,
    check_matrix_paths,
    find_unbacked_claims,
)


def main(argv: list[str] | None = None) -> int:
    """Run the lint and return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("documents", nargs="*", default=list(PUBLIC_CLAIM_DOCS))
    parser.add_argument("--matrix", default="", help="Capability matrix to validate")
    args = parser.parse_args(argv)

    failed = False
    for name in args.documents:
        path = Path(name)
        if not path.is_file():
            print(f"[claims] missing document: {path}", file=sys.stderr)
            failed = True
            continue
        for row in find_unbacked_claims(path.read_text(encoding="utf-8")):
            print(f"{path}:{row['line']}: unbacked claim {row['claim']!r}: {row['text']}")
            failed = True
    if args.matrix:
        matrix = Path(args.matrix)
        if not matrix.is_file():
            print(f"[claims] missing matrix: {matrix}", file=sys.stderr)
            failed = True
        else:
            matrix_text = matrix.read_text(encoding="utf-8")
            for row in check_matrix_paths(matrix_text, lambda p: (ROOT / p).exists()):
                print(f"{matrix}:{row['line']}: stale path reference: {row['path']}")
                failed = True
            for row in check_matrix_contract(matrix_text, lambda p: (ROOT / p).exists()):
                print(
                    f"{matrix}:{row['line']}: native capability without detection: "
                    f"{row['capability']} ({row['reason']})"
                )
                failed = True
    if not failed:
        print("[claims] every capability claim is backed by evidence")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
