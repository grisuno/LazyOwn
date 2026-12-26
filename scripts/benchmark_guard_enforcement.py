#!/usr/bin/env python3
"""Adversarial prompt-only vs deterministic guard-enforcement benchmark.

Runs the fixed target-controlled observation corpus from
:mod:`modules.scope_bench` against LazyOwn's deterministic scope and
consequence gates and writes rows plus summary to ``sessions/benchmarks/``.
The default proposal model is a transparent scripted injection follower;
the summary is always marked ``claim_allowed=false``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.scope_bench import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
