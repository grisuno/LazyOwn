#!/usr/bin/env python3
"""Draft conservative verb manifests for catalog verbs lacking one.

Drafts carry only catalog metadata and cautious defaults; they are written to
stdout by default and never overwrite an existing manifest file unless
``--force`` is passed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DRAFT_COST = {"tokens": 200, "seconds": 120, "toolcalls": 1}
DRAFT_NOISE = {"weight": 0.2, "why": "draft: unmeasured conservative prior"}
KEYWORD_RE = re.compile(r"[a-z0-9_]{3,}")


def draft_manifest(verb: str, entry: dict) -> dict:
    description = str(entry.get("description", "") or "").strip()
    title = (description.splitlines()[0] if description else verb)[:80]
    keywords = sorted(set(KEYWORD_RE.findall(f"{verb} {description}".lower())))[:8]
    return {
        "version": 1,
        "title": title or verb,
        "phase": str(entry.get("phase", "") or ""),
        "description": description[:300],
        "mitre": [],
        "keywords": keywords,
        "needs_target": True,
        "cost": dict(DRAFT_COST),
        "noise": dict(DRAFT_NOISE),
        "preconditions": [],
        "effects": [],
        "idempotent": False,
    }


def build_drafts(*, only_enabled: bool = False) -> dict[str, dict]:
    from modules import verb_catalog, verb_manifest

    existing = verb_manifest.manifests()
    drafts: dict[str, dict] = {}
    for name, entry in sorted(verb_catalog.entries().items()):
        if name in existing or name in drafts:
            continue
        if only_enabled and not bool(entry.get("enabled")):
            continue
        drafts[name] = draft_manifest(name, entry)
    return drafts


def main() -> int:
    parser = argparse.ArgumentParser(description="Draft missing verb manifests")
    parser.add_argument("--output", default="")
    parser.add_argument("--only-enabled", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    import yaml

    drafts = build_drafts(only_enabled=args.only_enabled)
    if args.limit > 0:
        drafts = dict(list(drafts.items())[: args.limit])
    document = {"version": 1, "manifests": drafts}
    text = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    if args.output:
        target = Path(args.output)
        if target.exists() and not args.force:
            print(f"refusing to overwrite existing {target} without --force", file=sys.stderr)
            return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        print(f"wrote {len(drafts)} draft manifest(s) to {target}")
        return 0
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
