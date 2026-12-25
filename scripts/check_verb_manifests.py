#!/usr/bin/env python3
"""Validate verb manifests and report catalog coverage.

Exit code 0 when every manifest entry parses and the manifest file is a valid
mapping; 1 when any entry is invalid or the document is malformed. Untyped
verbs are reported for operators to draft with ``draft_verb_manifests.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(path: Path) -> list[str]:
    from modules.verb_manifest import parse_manifest

    try:
        import yaml
    except ImportError:
        return ["PyYAML is unavailable"]
    if not path.is_file():
        return [f"manifest file missing: {path}"]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        raw = yaml.safe_load(text)
    except Exception as exc:
        return [f"manifest file unreadable: {exc}"]
    if not isinstance(raw, dict):
        return ["manifest document must be a mapping"]
    entries = raw.get("manifests")
    if not isinstance(entries, dict):
        return ["manifest document requires a manifests mapping"]
    errors: list[str] = []
    for verb, entry in entries.items():
        try:
            parse_manifest(str(verb), entry)
        except Exception as exc:
            errors.append(f"{verb}: {exc}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate verb manifests")
    parser.add_argument("--manifest-path", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    from modules import verb_catalog, verb_manifest

    path = Path(args.manifest_path) if args.manifest_path else verb_manifest.DEFAULT_MANIFEST_PATH
    errors = _load(path)
    typed = verb_manifest.manifests(path)
    catalog = verb_catalog.entries()
    untyped = sorted(name for name in catalog if name not in typed)
    report = {
        "manifest_path": str(path),
        "typed": len(typed),
        "catalog_verbs": len(catalog),
        "untyped": len(untyped),
        "untyped_verbs": untyped[:50],
        "errors": errors,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"manifests: {len(typed)} typed / {len(catalog)} catalog verbs, {len(untyped)} untyped")
        if untyped:
            print("untyped sample: " + ", ".join(untyped[:20]))
        for error in errors:
            print(f"invalid: {error}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
