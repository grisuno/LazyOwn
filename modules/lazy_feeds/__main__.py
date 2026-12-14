"""``python3 -m modules.lazy_feeds``: the shell-free sync entry point.

The per-feed lazyaddons execute this module (``python3 -m modules.lazy_feeds
sync kev``) so a feed command never depends on the cmd2 shell being loaded.
The ``lazyfeed`` shell command reuses the same engine functions directly.
"""

from __future__ import annotations

import argparse
import sys

from modules.lazy_feeds import render
from modules.lazy_feeds import sync as feed_sync


def main(argv: list[str] | None = None) -> int:
    """Run the feed engine CLI.

    Args:
        argv: Argument vector (``sys.argv[1:]`` by default).

    Returns:
        Process exit code: 0 when at least one feed synced (or the command
        was informational), 1 when every requested sync failed.
    """
    parser = argparse.ArgumentParser(prog="lazyfeed", description="LazyOwn vulnerability feed engine")
    sub = parser.add_subparsers(dest="command", required=True)
    sync_parser = sub.add_parser("sync", help="download, parse and store feeds")
    sync_parser.add_argument("feeds", nargs="*", help="feed names (default: every enabled feed)")
    sync_parser.add_argument("--force", action="store_true", help="ignore caches and HTTP validators")
    sync_parser.add_argument("--years", default="", help="nvd year set (modified,recent,2024,...)")
    sync_parser.add_argument("--ecosystems", default="", help="osv ecosystem set (PyPI,npm,...)")
    list_parser = sub.add_parser("list", help="show declared feeds")
    list_parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if args.command == "list":
        feeds = load_feeds()
        if args.json:
            import json

            print(json.dumps({name: spec.to_dict() for name, spec in feeds.items()}, indent=2))
        else:
            for name, spec in feeds.items():
                state = "on " if spec.enabled else "off"
                stock = "stock" if spec.stock else "     "
                print(f"{state} {stock} {name:<14} ttl={spec.ttl_sec:<8} {spec.title}")
        return 0

    overrides: dict[str, str] = {}
    if args.years:
        overrides["years"] = args.years
    if args.ecosystems:
        overrides["ecosystems"] = args.ecosystems
    results = feed_sync.sync_all(args.feeds or None, force=args.force, overrides=overrides)
    print(render.render_sync(results))
    return 0 if any(result.ok for result in results) else 1


def load_feeds():
    """Return the declared feed catalogue.

    Returns:
        Mapping name -> :class:`~modules.lazy_feeds.spec.FeedSpec`.
    """
    from modules.lazy_feeds.registry import load_all

    return load_all()


if __name__ == "__main__":
    sys.exit(main())
