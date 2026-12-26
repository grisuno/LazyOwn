"""Campaign credit-assignment shell commands."""

from __future__ import annotations

import json
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_succ


class LazyCreditCommandSet(LazyOwnCommandSet):
    """Inspect, fit and export per-intent rank-credit data."""

    phase = "orchestration"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_credit(self, line):
        """Inspect and fit the campaign credit-assignment ledger.

        Usage:
            lazy_credit report [--limit N]   config, fitted model and recent rows
            lazy_credit train                fit the shrinkage model from the ledger
            lazy_credit export [file] [--limit N]  write JSONL credit rows
        """
        from modules.loop import credit

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "report"
        limit = 0
        if "--limit" in args:
            try:
                limit = max(0, int(args[args.index("--limit") + 1]))
            except (IndexError, ValueError):
                limit = 0
                print_error("--limit expects a positive integer")
                return
        if action == "report":
            print_msg(json.dumps(credit.report(limit=limit or 200), indent=2, ensure_ascii=False, default=str))
            return
        if action == "train":
            model = credit.train()
            print_succ(
                f"credit model trained: samples={model.get('samples', 0)} groups={len(model.get('groups') or {})}"
            )
            return
        if action == "export":
            positional = [item for item in args[1:] if not item.startswith("--")]
            destination = positional[0] if positional else None
            if destination and positional:
                try:
                    int(args[args.index(positional[0]) + 1])
                    destination = None
                except (ValueError, IndexError):
                    pass
            path = credit.export_rows(destination, limit=limit)
            print_succ(f"credit ledger exported: {path}")
            return
        print_error(f"unknown lazy_credit action: {action}")


def register(registry):
    """Register the command set with the CLI registry.

    Args:
        registry: CLI command registry.
    """
    registry.add(LazyCreditCommandSet)
