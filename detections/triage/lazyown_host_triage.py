#!/usr/bin/env python3
"""Read-only host triage wrapper for LazyOwn activity indicators."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    """Parse CLI arguments, run triage and print JSON findings."""
    from modules.loop import host_triage

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-dir", default="sessions")
    parser.add_argument("--ports-from", default="")
    parser.add_argument("--log", action="append", default=[])
    parser.add_argument("--proc-from", default="")
    parser.add_argument("--no-proc-scan", action="store_true")
    parser.add_argument("--exit-code", action="store_true")
    args = parser.parse_args()
    result = host_triage.run_triage(
        sessions_dir=args.sessions_dir,
        ports_from=args.ports_from,
        log_paths=args.log,
        proc_from=args.proc_from,
        scan_proc=not args.no_proc_scan,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if args.exit_code and result["count"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
