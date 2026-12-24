#!/usr/bin/env python3
"""Record, verify or export the LazyOwn external toolchain lock/SBOM."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.toolchain_pins import (  # noqa: E402
    LOCK_PATH,
    build_external_sbom,
    collect_lock,
    compare_artifacts,
    diff_locks,
    write_lock,
)


def main(argv: list[str] | None = None) -> int:
    """Run lock, verify, sbom or compare."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("write", "verify", "sbom", "compare"))
    parser.add_argument("--path", default=str(LOCK_PATH))
    parser.add_argument("--out", default="external/toolchain.sbom.json")
    parser.add_argument("--first", default="")
    parser.add_argument("--second", default="")
    args = parser.parse_args(argv)
    lock_path = Path(args.path)
    if args.action == "write":
        print(f"toolchain lock written: {write_lock(lock_path)}")
        return 0
    if args.action == "verify":
        if not lock_path.is_file():
            print(f"missing lock: {lock_path}", file=sys.stderr)
            return 1
        problems = diff_locks(json.loads(lock_path.read_text(encoding="utf-8")), collect_lock())
        for problem in problems:
            print(problem, file=sys.stderr)
        print("toolchain lock matches" if not problems else f"{len(problems)} mismatch(es)")
        return 1 if problems else 0
    if args.action == "sbom":
        lock = json.loads(lock_path.read_text(encoding="utf-8")) if lock_path.is_file() else collect_lock()
        document = build_external_sbom(lock)
        Path(args.out).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"external SBOM: {len(document['components'])} components -> {args.out}")
        return 0
    if not args.first or not args.second:
        print("compare requires --first and --second artefact directories", file=sys.stderr)
        return 2
    result = compare_artifacts(Path(args.first), Path(args.second))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not (result["changed"] or result["missing"] or result["extra"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
