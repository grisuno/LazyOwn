"""LazyFeeds shell commands: the ``lazyfeed`` operator surface."""

from __future__ import annotations

import json
import shlex

from cli.commands._base import LazyOwnCommandSet, extract_flag
from utils import print_error, print_msg, print_warn


class FeedsCommandSet(LazyOwnCommandSet):
    """Operate the YAML-declared vulnerability feed library.

    One verb routes subcommands to the engine modules, so the shell stays a
    thin adapter over :mod:`modules.lazy_feeds`.
    """

    phase = "recon"
    category = "00. Feeds"

    def do_lazyfeed(self, line):
        """Operate the vulnerability feed library.

        Usage:
            lazyfeed list                       declared feeds and their state
            lazyfeed show <name>                one feed's full declaration
            lazyfeed sync [name ...] [--force] [--years SET] [--ecosystems SET]
                                                download, parse and store feeds
            lazyfeed stock [--service S] [--cve C] [--source S] [--limit N]
                                                exploit stock the feeds provide
            lazyfeed stage <id> [--run]         show (or run) one stock item's commands
            lazyfeed intel <cve> [--json]       fused intelligence for one CVE
            lazyfeed explain <cwe>              CWE explanation, mitigations, CAPEC
            lazyfeed technique <Txxxx>          ATT&CK technique details
            lazyfeed lab <cve>                 Vulhub practice lab for a CVE
            lazyfeed versions <product> [ver]   vulnerabilities affecting a version

        Feeds live in lazyaddons/cve_<name>.yaml; synced artefacts in
        sessions/feeds/. Network access honours LAZYOWN_CVE_FEEDS.
        """
        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0].lower() if args else "list"
        rest = args[1:]
        handlers = {
            "list": self._list,
            "show": self._show,
            "sync": self._sync,
            "stock": self._stock,
            "stage": self._stage,
            "intel": self._intel,
            "explain": self._explain,
            "technique": self._technique,
            "lab": self._lab,
            "versions": self._versions,
        }
        handler = handlers.get(action)
        if handler is None:
            print_error(
                "Unknown action; usage: lazyfeed list|show|sync|stock|stage|intel|explain|technique|lab|versions"
            )
            return
        handler(rest)

    def _list(self, args: list[str]) -> None:
        """Print every declared feed."""
        from modules.lazy_feeds import registry

        feeds = registry.load_all()
        if not feeds:
            print_warn("No feeds declared (lazyaddons/cve_*.yaml)")
            return
        print_msg(f"{len(feeds)} feed(s):")
        for name, spec in feeds.items():
            state = "on " if spec.enabled else "off"
            stock = "stock" if spec.stock else "     "
            print_msg(f"  {state} {stock} {name:<14} ttl={spec.ttl_sec:<8} {spec.title}")

    def _show(self, args: list[str]) -> None:
        """Print one feed's declaration."""
        from modules.lazy_feeds import registry

        if not args:
            print_error("usage: lazyfeed show <name>")
            return
        spec = registry.get(args[0])
        if spec is None:
            print_error(f"unknown feed {args[0]!r}")
            return
        print_msg(json.dumps(spec.to_dict(), indent=2))

    def _sync(self, args: list[str]) -> None:
        """Sync feeds."""
        from modules.lazy_feeds import render, sync

        force = "--force" in args
        years = extract_flag(args, "--years") or ""
        ecosystems = extract_flag(args, "--ecosystems") or ""
        names = [
            token
            for index, token in enumerate(args)
            if not token.startswith("--") and (index == 0 or args[index - 1] not in ("--years", "--ecosystems"))
        ]
        overrides = {}
        if years:
            overrides["years"] = years
        if ecosystems:
            overrides["ecosystems"] = ecosystems
        results = sync.sync_all(names or None, force=force, overrides=overrides)
        print_msg(render.render_sync(results))

    def _stock(self, args: list[str]) -> None:
        """List exploit stock rows."""
        from modules.lazy_feeds import render, stock

        try:
            limit = int(extract_flag(args, "--limit") or 50)
        except ValueError:
            limit = 50
        rows = stock.stock_rows(
            service=extract_flag(args, "--service") or "",
            cve=extract_flag(args, "--cve") or "",
            source=extract_flag(args, "--source") or "",
            limit=limit,
        )
        print_msg(render.render_stock(rows))

    def _stage(self, args: list[str]) -> None:
        """Show or run one stock item's staging commands."""
        from modules.lazy_feeds import stock

        if not args:
            print_error("usage: lazyfeed stage <id> [--run]")
            return
        result = stock.stage(args[0], run="--run" in args)
        if not result.get("ok") and result.get("error"):
            print_error(str(result["error"]))
            return
        print_msg(f"{result.get('id')}  {result.get('title', '')}")
        for command in result.get("commands") or []:
            print_msg(f"  $ {command}")
        if result.get("output"):
            print_msg(str(result["output"])[:4000])
        elif not result.get("executed"):
            print_msg("Add --run to execute them.")

    def _intel(self, args: list[str]) -> None:
        """Print fused CVE intelligence."""
        from modules.lazy_feeds import intel, render

        if not args:
            print_error("usage: lazyfeed intel <cve> [--json]")
            return
        record = intel.cve_intel(args[0])
        if "--json" in args:
            print_msg(json.dumps(record, indent=2, default=str))
        else:
            print_msg(render.render_intel(record))

    def _explain(self, args: list[str]) -> None:
        """Print a CWE explanation."""
        from modules.lazy_feeds import intel, render

        if not args:
            print_error("usage: lazyfeed explain <cwe>")
            return
        print_msg(render.render_explain(intel.explain(args[0])))

    def _technique(self, args: list[str]) -> None:
        """Print one ATT&CK technique."""
        from modules.lazy_feeds import intel, render

        if not args:
            print_error("usage: lazyfeed technique <Txxxx>")
            return
        print_msg(render.render_technique(intel.technique(args[0])))

    def _lab(self, args: list[str]) -> None:
        """Print the Vulhub lab for a CVE."""
        from modules.lazy_feeds import intel

        if not args:
            print_error("usage: lazyfeed lab <cve>")
            return
        record = intel.lab(args[0])
        if not record.get("labs"):
            print_warn(f"no Vulhub lab for {record.get('cve') or args[0]} (sync vulhub first)")
            return
        for row in record["labs"]:
            print_msg(f"{row.get('cve')}  {row.get('path')}  {row.get('url')}")
        for command in record.get("commands") or []:
            print_msg(f"  $ {command}")

    def _versions(self, args: list[str]) -> None:
        """Print vulnerabilities affecting one product version."""
        from modules.lazy_feeds import intel, render

        if not args:
            print_error("usage: lazyfeed versions <product> [version]")
            return
        product = args[0]
        version = args[1] if len(args) > 1 else ""
        rows = intel.versions(product, version)
        print_msg(render.render_versions(rows, product, version))


__all__ = ["FeedsCommandSet"]
