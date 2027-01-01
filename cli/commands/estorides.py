"""Estorides integration commands — bidirectional feedback loop with passive OSINT.

Commands:
    estorides_seed     Feed LazyOwn hosts into Estorides for passive discovery.
    estorides_import   Import Estorides-discovered entities into LazyOwn DB (optional approved scope).
    estorides_loop     Run the full bidirectional feedback loop (N iterations).
    estorides_surface  Show the combined active + passive attack surface.
"""

from __future__ import annotations

import json
import logging

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules.estorides_importer import (
    ESTORIDES_CASES_DB,
    ESTORIDES_CLI,
    ESTORIDES_DIR,
    EstoridesCaseReader,
    EstoridesStixParser,
    EstoridesToLazyOwnBridge,
    FeedbackLoop,
    LanBundleReader,
    ScopeApproval,
    entities_as_lazyown_document,
    extract_seeds_from_db,
    extract_seeds_from_hosts_file,
    extract_seeds_from_scope,
    extract_seeds_from_world_model,
    parse_pivot_document,
    run_estorides_discover,
    run_estorides_pivot,
    sessions_dir,
)
from utils import (
    GREEN,
    RESET,
    YELLOW,
    print_msg,
    print_warn,
    recon_category,
)

_log = logging.getLogger(__name__)


def _yellow(text: str) -> str:
    return f"{YELLOW}{text}{RESET}"


def _green(text: str) -> str:
    return f"{GREEN}{text}{RESET}"


class EstoridesCommandSet(LazyOwnCommandSet):
    """Bidirectional Estorides <-> LazyOwn integration commands."""

    phase = "recon"
    category = "01. Reconnaissance"

    def _check_estorides(self) -> bool:
        """Check that estorides is cloned and available."""
        if not ESTORIDES_DIR.exists():
            print_warn("Estorides is not installed. Run:  estorides  (lazyaddon)")
            print_msg(f"Expected at: {ESTORIDES_DIR}")
            return False
        if not ESTORIDES_CLI.exists():
            print_warn(f"estorides CLI not found at {ESTORIDES_CLI}")
            return False
        return True

    def _verified_operator_principal(self) -> str:
        """Return the logged-in CLI operator name, or an empty string."""
        try:
            from modules.cli_auth import get_current_operator

            name = str(get_current_operator() or "").strip()
            if name:
                return name
        except Exception as exc:
            _log.debug("CLI operator identity lookup failed: %s", exc)
        shell = self._resolve_shell()
        return str(getattr(shell, "operator_name", "") or "").strip()

    def _headless_mode(self) -> bool:
        """Return True when no interactive operator can approve scope changes."""
        if self.headless:
            return True
        try:
            import utils as _utils

            return bool(getattr(_utils, "HEADLESS", False))
        except Exception:
            return False

    def _confirm_scope_expansion(
        self,
        bridge: EstoridesToLazyOwnBridge,
        entities,
        *,
        want_scope: bool,
        pre_approved: bool,
        reason: str,
    ) -> ScopeApproval | None:
        """Show exact scope additions and obtain a verified approval record."""
        if not want_scope:
            return None
        additions = bridge.preview_scope_additions(entities)
        if not additions:
            print_msg("No new validated scope entries to add.")
            return None
        print_msg(f"\n{_yellow('Scope additions')} ({len(additions)}):")
        for entry in additions:
            print_msg(f"  + {entry}")
        if pre_approved:
            if self._headless_mode():
                print_warn("Scope expansion refused: --yes is disabled in headless/autonomous mode.")
                return None
            approved = True
            source = "cli:--yes"
        else:
            if self._headless_mode():
                print_warn("Scope expansion requires interactive operator confirmation; scope unchanged.")
                return None
            from modules.surface_ops import parse_confirm

            noun = "entry" if len(additions) == 1 else "entries"
            answer = self.ask(
                f"Add {len(additions)} validated scope {noun} to payload.json? [y/N] ",
                "n",
            )
            approved = parse_confirm(answer)
            source = "cli:interactive"
        if not approved:
            print_warn("Scope unchanged (approval declined).")
            return None
        principal = self._verified_operator_principal()
        if not principal:
            print_warn("Scope expansion requires an authenticated CLI operator (run 'login'); scope unchanged.")
            return None
        approval = ScopeApproval(
            principal=principal,
            reason=reason or "operator approved Estorides scope expansion",
            source=source,
        )
        try:
            approval.normalized()
        except ValueError as exc:
            print_warn(f"Scope expansion refused: {exc}")
            return None
        return approval

    # ------------------------------------------------------------------
    # estorides_seed
    # ------------------------------------------------------------------

    @cmd2.with_category(recon_category)
    def do_estorides_seed(self, line: str) -> None:
        """Feed LazyOwn hosts/domains into Estorides for passive OSINT discovery.

        Usage:
            estorides_seed [--source <src>] [--max-depth <n>] [--max-steps <n>]

        Seed sources:
            all          - All available sources (default)
            world_model  - From sessions/world_model.json
            hosts_file   - From sessions/hostsdiscovery.txt
            db           - From lazyown.db hosts table
            scope        - From payload.json scope list
            <ip/domain>  - Manual seed value

        Examples:
            estorides_seed                          # seed all sources
            estorides_seed --source hosts_file      # only from hostsdiscovery.txt
            estorides_seed --source scope --max-depth 3
            estorides_seed 10.10.14.141             # manual seed
        """
        if not self._check_estorides():
            return

        args = line.strip().split()
        max_depth = 2
        max_steps = 10
        sources: str | None = None
        manual_seeds: list[str] = []

        i = 0
        while i < len(args):
            if args[i] == "--source" and i + 1 < len(args):
                sources = args[i + 1]
                i += 2
            elif args[i] == "--max-depth" and i + 1 < len(args):
                try:
                    max_depth = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            elif args[i] == "--max-steps" and i + 1 < len(args):
                try:
                    max_steps = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            else:
                manual_seeds.append(args[i])
                i += 1

        seeds: list[tuple[str, str]] = []

        if manual_seeds:
            for s in manual_seeds:
                from modules.estorides_importer import ipaddress as _ip

                try:
                    _ip.ip_address(s)
                    seeds.append(("ipv4", s))
                except ValueError:
                    seeds.append(("domain", s))

        if not manual_seeds:
            source = sources or "all"
            if source in ("all", "world_model"):
                seeds.extend(extract_seeds_from_world_model())
            if source in ("all", "hosts_file"):
                seeds.extend(extract_seeds_from_hosts_file())
            if source in ("all", "db"):
                seeds.extend(extract_seeds_from_db())
            if source in ("all", "scope"):
                seeds.extend(extract_seeds_from_scope())

        if not seeds:
            print_warn("No seeds found. Run lazynmap first or add hosts via db_hosts -a.")
            return

        print_msg(f"{_green('Feeding')} {len(seeds)} seeds into Estorides...")
        cases_created: list[str] = []
        total_domains = 0
        total_entities = 0

        sessions_root = sessions_dir()
        sessions_root.mkdir(parents=True, exist_ok=True)
        for seed_type, seed_value in seeds:
            out_path = str(sessions_root / f"estorides_seed_{seed_value.replace('/', '_').replace(':', '_')}.json")
            surface = run_estorides_discover(
                seed_type=seed_type,
                seed_value=seed_value,
                max_depth=max_depth,
                max_steps=max_steps,
                out_json=out_path,
            )
            if surface is None:
                print_warn(f"  Failed: {seed_type}:{seed_value}")
                continue

            case_id = surface.get("case_id", "")
            if case_id:
                cases_created.append(case_id)
            domains = surface.get("domains", [])
            entities = surface.get("entities_seen", 0)
            total_domains += len(domains)
            total_entities += entities

            print_msg(f"  {_green(seed_value):<30}  +{len(domains)} domains  +{entities} entities  case={case_id}")

        print_msg(f"\n{_green('Done.')} {len(cases_created)} cases created.")
        print_msg(f"  Total domains discovered:  {total_domains}")
        print_msg(f"  Total entities seen:       {total_entities}")
        if cases_created:
            print_msg(f"  Run 'estorides_import --from case {cases_created[0]}' to import into LazyOwn.")

    # ------------------------------------------------------------------
    # estorides_plate
    # ------------------------------------------------------------------

    @cmd2.with_category(recon_category)
    def do_estorides_plate(self, line: str) -> None:
        """Autonomous OSINT loop from a vehicle plate into LazyOwn.

        Usage:
            estorides_plate <plate> [--depth N] [--steps N] [--deadline S]
                                   [--cli PATH] [--no-world] [--scope] [--yes]
                                   [--reason TEXT]

        Runs Estorides' recursive pivot (plate -> owner name -> phone/email/
        username/web -> ...), imports hosts into the DB and feeds the intel
        graph plus the ``osint`` section of ``sessions/world_model.json``.
        The authorized scope is not expanded unless ``--scope`` is given and
        an authenticated operator confirms. The prompt lists the exact
        validated additions; ``--yes`` skips it only outside headless or
        autonomous execution.
        """
        from pathlib import Path as _Path

        args = (line or "").strip().split()
        if not args:
            print_warn("Usage: estorides_plate <plate> [--depth N] [--steps N] [--deadline S]")
            return
        plate = ""
        depth, steps, deadline = 3, 60, 120.0
        cli_path: str | None = None
        write_world = True
        want_scope = False
        pre_approved = False
        approval_reason = "operator approved Estorides scope expansion"
        i = 0
        while i < len(args):
            token = args[i]
            if token == "--depth" and i + 1 < len(args):
                try:
                    depth = max(1, min(int(args[i + 1]), 4))
                except ValueError:
                    pass
                i += 2
            elif token == "--steps" and i + 1 < len(args):
                try:
                    steps = max(1, min(int(args[i + 1]), 200))
                except ValueError:
                    pass
                i += 2
            elif token == "--deadline" and i + 1 < len(args):
                try:
                    deadline = max(1.0, min(float(args[i + 1]), 120.0))
                except ValueError:
                    pass
                i += 2
            elif token == "--cli" and i + 1 < len(args):
                cli_path = args[i + 1]
                i += 2
            elif token == "--no-world":
                write_world = False
                i += 1
            elif token == "--scope":
                want_scope = True
                i += 1
            elif token == "--yes":
                pre_approved = True
                i += 1
            elif token == "--reason" and i + 1 < len(args):
                approval_reason = args[i + 1].strip() or approval_reason
                i += 2
            else:
                if not plate:
                    plate = token
                i += 1
        if not plate:
            print_warn("No plate given.")
            return
        print_msg(f"{_green('Pivot')} {plate} (depth={depth}, steps={steps})...")
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in plate)[:80]
        sessions_root = sessions_dir()
        out_json = str(sessions_root / f"estorides_pivot_{safe}.json")
        sessions_root.mkdir(parents=True, exist_ok=True)
        document = run_estorides_pivot(
            plate, out_json=out_json, depth=depth, steps=steps, deadline=deadline,
            timeout=max(deadline + 30.0, 30.0), cli_path=cli_path,
        )
        if document is None:
            print_warn("Estorides pivot produced no output. Check ESTORIDES_DIR/--cli and source keys.")
            return
        entities, links = parse_pivot_document(document)
        if not entities:
            print_warn("No entities discovered for this plate.")
            return
        counts: dict[str, int] = {}
        for ent in entities:
            counts[ent.entity_type] = counts.get(ent.entity_type, 0) + 1
        for etype in sorted(counts):
            sample = ", ".join(e.value for e in entities if e.entity_type == etype)[:100]
            print_msg(f"  {etype:<12} {counts[etype]:>4}  {sample}")
        bridge = EstoridesToLazyOwnBridge()
        approval = self._confirm_scope_expansion(
            bridge,
            entities,
            want_scope=want_scope,
            pre_approved=pre_approved,
            reason=approval_reason,
        )
        imported = bridge.import_entities(
            entities,
            add_to_scope=approval is not None,
            add_to_db=True,
            scope_approval=approval,
        )
        print_msg(
            f"DB: +{imported.hosts_added} host(s); scope: +{imported.scope_entries_added}; "
            f"{imported.entities_total} entities"
        )
        if write_world:
            try:
                from modules.surface_ops import write_world_model_hosts, write_world_model_intel

                sessions = str(sessions_root)
                _Path(sessions).mkdir(parents=True, exist_ok=True)
                lazy_doc = entities_as_lazyown_document(entities, links)
                hosts_added = write_world_model_hosts(lazy_doc, sessions)
                intel_stats = write_world_model_intel(lazy_doc, sessions)
                print_msg(
                    f"world_model.json: +{hosts_added} host(s), "
                    f"+{intel_stats['entities_added']} osint entities, {intel_stats['edges']} edges"
                )
            except OSError as exc:
                print_warn(f"world_model update failed: {exc}")
        try:
            from modules.attack_surface3d import build_attack_graph, refresh_summary
            from modules.estorides_fusion import merge_export_file

            merge_export_file(lazy_doc if write_world else entities_as_lazyown_document(entities, links),
                              str(sessions_root))
            attack = build_attack_graph(str(sessions_root))
            refresh_summary(attack, str(sessions_root))
            print_msg(f"intel graph refreshed: {len(attack['nodes'])} nodes, {len(attack['edges'])} edges")
        except Exception as exc:
            print_warn(f"graph refresh skipped: {exc}")

    # ------------------------------------------------------------------
    # estorides_import
    # ------------------------------------------------------------------

    @cmd2.with_category(recon_category)
    def do_estorides_import(self, line: str) -> None:
        """Import Estorides-discovered entities into LazyOwn database and scope.

        Usage:
            estorides_import [--from <source>] [--case-id <id>] [--scope [--yes]]
                             [--reason <text>] [--no-db] [--preview]

        Import sources:
            case        - Read from estorides case store (SQLite)
            stix        - Parse STIX 2.1 bundles from estorides data/
            lan         - Read Estorides LAN bundle (data/lan_output or
                          sessions/lan_inventory.json) into DB (scope only with --scope)
            all         - All available sources (default)

        Options:
            --from <s>      Source to import from (case, stix, lan, all)
            --case-id <id>  Import a specific case by ID
            --scope         Add validated hosts to payload.json scope (prompts)
            --yes           Approve scope expansion without prompting only outside
                            headless/autonomous execution (requires --scope)
            --reason <text> Approval reason recorded in the scope audit trail
            --no-db         Do not add discovered assets to lazyown.db
            --preview       Preview entities only, do not import

        Examples:
            estorides_import                          # import all (DB only)
            estorides_import --from stix              # from STIX bundles
            estorides_import --from case --case-id a1b2c3d4
            estorides_import --scope                  # review then authorize scope
            estorides_import --preview                # preview only
        """
        if not self._check_estorides():
            return

        args = line.strip().split()
        source = "all"
        case_id: str | None = None
        want_scope = False
        pre_approved = False
        approval_reason = "operator approved Estorides scope expansion"
        add_db = True
        preview = False

        i = 0
        while i < len(args):
            if args[i] == "--from" and i + 1 < len(args):
                source = args[i + 1]
                i += 2
            elif args[i] == "--case-id" and i + 1 < len(args):
                case_id = args[i + 1]
                i += 2
            elif args[i] == "--scope":
                want_scope = True
                i += 1
            elif args[i] == "--yes":
                pre_approved = True
                i += 1
            elif args[i] == "--reason" and i + 1 < len(args):
                approval_reason = args[i + 1].strip() or approval_reason
                i += 2
            elif args[i] == "--no-scope":
                want_scope = False
                i += 1
            elif args[i] == "--no-db":
                add_db = False
                i += 1
            elif args[i] == "--preview":
                preview = True
                i += 1
            else:
                i += 1

        all_entities = []

        if source in ("all", "case"):
            reader = EstoridesCaseReader()
            if reader.available:
                stats = reader.stats()
                print_msg(f"Case store: {stats.get('cases', 0)} cases, {stats.get('entities', 0)} entities")
                entities = reader.get_host_entities(case_id=case_id)
                all_entities.extend(entities)
                reader.close()
            else:
                print_warn(f"Case store not found at {ESTORIDES_CASES_DB}")

        if source in ("all", "stix"):
            parser = EstoridesStixParser()
            if parser.available:
                entities = parser.parse()
                all_entities.extend(entities)
                grouped = parser.parse_by_type()
                for etype, values in sorted(grouped.items()):
                    print_msg(f"  STIX {etype}: {len(values)} unique")
            else:
                print_warn("No STIX bundles found. Run 'estorides stix --out data/...' first.")

        if source in ("all", "lan"):
            lan_reader = LanBundleReader()
            if lan_reader.available:
                entities = lan_reader.parse()
                all_entities.extend(entities)
                print_msg(
                    f"  LAN devices: {len(lan_reader.read_devices())}, "
                    f"attack targets: {len(lan_reader.attack_targets())}"
                )
            else:
                print_warn(
                    "No LAN bundle found. Copy estorides data/lan_output/lan_*.json "
                    "into sessions/ (or set ESTORIDES_DIR) and retry."
                )

        if not all_entities:
            print_warn("No entities found to import.")
            print_msg("Run 'estorides_seed' first to populate data, then import.")
            return

        print_msg(f"\n{len(all_entities)} total entities found.")

        if preview:
            self._preview_entities(all_entities)
            return

        bridge = EstoridesToLazyOwnBridge()
        approval = self._confirm_scope_expansion(
            bridge,
            all_entities,
            want_scope=want_scope,
            pre_approved=pre_approved,
            reason=approval_reason,
        )
        result = bridge.import_entities(
            all_entities,
            add_to_scope=approval is not None,
            add_to_db=add_db,
            scope_approval=approval,
        )

        print_msg(f"\n{_green('Import complete:')}")
        print_msg(f"  Entities processed: {result.entities_total}")
        print_msg(f"  New hosts in DB:    {result.hosts_added}")
        print_msg(f"  Existing hosts:     {result.hosts_existing}")
        print_msg(f"  New scope entries:  {result.scope_entries_added}")
        print_msg(f"  IPs found:          {result.ips_found}")
        print_msg(f"  Domains found:      {result.domains_found}")
        print_msg(f"  CVEs found:         {result.cves_found}")
        print_msg(f"  Emails/contacts:    {result.emails_found}")

        if result.errors:
            for err in result.errors:
                print_warn(f"  Error: {err}")

        if result.hosts_added > 0 or result.scope_entries_added > 0:
            print_msg("\nNext: 'scope' to review, 'lazynmap' or 'nuclei' on new targets.")

    def _preview_entities(self, entities) -> None:
        """Show a preview of entities grouped by type."""
        grouped: dict[str, list[str]] = {}
        for ent in entities:
            grouped.setdefault(ent.entity_type, []).append(ent.value)

        print_msg(f"\n{_yellow('Preview')} — entities by type:")
        for etype in sorted(grouped):
            values = grouped[etype][:10]
            print_msg(f"  {etype:<12} ({len(grouped[etype])}): {', '.join(values)}")
            if len(grouped[etype]) > 10:
                print_msg(f"           ... and {len(grouped[etype]) - 10} more")

    # ------------------------------------------------------------------
    # estorides_loop
    # ------------------------------------------------------------------

    @cmd2.with_category(recon_category)
    def do_estorides_loop(self, line: str) -> None:
        """Run the bidirectional Estorides <-> LazyOwn feedback loop.

        Each iteration:
          1. Extract seeds from LazyOwn (world model, scope, DB, hosts files)
          2. Feed each seed into Estorides discover for passive OSINT
          3. Import new entities back into LazyOwn DB (scope stays unchanged
             unless separately authorized through 'estorides_import --scope')
          4. New entities become seeds for the next iteration
          5. Runs lazynmap / nuclei if operator opts in on new targets

        The loop converges when no new assets are discovered or max
        iterations is reached.

        Usage:
            estorides_loop [--iter <n>] [--depth <n>] [--auto-scan]

        Options:
            --iter <n>       Max iterations (default: 3)
            --depth <n>      Discovery depth per seed (default: 2)
            --auto-scan      Automatically run lazynmap on new IPs discovered
                             by Estorides (requires active scanning permission)

        Examples:
            estorides_loop                    # 3 iterations, passive only
            estorides_loop --iter 5 --depth 3 # 5 iterations, deeper discovery
            estorides_loop --auto-scan        # auto-scan new IPs from OSINT
        """
        if not self._check_estorides():
            return

        args = line.strip().split()
        max_iter = 3
        max_depth = 2
        auto_scan = False

        i = 0
        while i < len(args):
            if args[i] == "--iter" and i + 1 < len(args):
                try:
                    max_iter = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            elif args[i] == "--depth" and i + 1 < len(args):
                try:
                    max_depth = int(args[i + 1])
                except ValueError:
                    pass
                i += 2
            elif args[i] == "--auto-scan":
                auto_scan = True
                i += 1
            else:
                i += 1

        print_msg(f"{_green('Estorides Feedback Loop')} — up to {max_iter} iterations")
        print_msg(f"  Depth per seed: {max_depth}")

        loop = FeedbackLoop(max_iterations=max_iter, max_depth=max_depth)
        result = loop.run(seed_methods=["world_model", "hosts_file", "scope"])

        print_msg(f"\n{_green('Loop complete.')}")
        print_msg(f"  Iterations:      {result['iterations_completed']}")
        print_msg(f"  Total seeds:     {result['total_seeds']}")
        print_msg(f"  Unique seeds:    {result['total_unique_seeds']}")
        print_msg(f"  New entities:    {result['total_entities_discovered']}")

        surface = result.get("combined_surface", {})
        print_msg(f"  Combined surface: {surface.get('total_unique', 0)} unique assets")
        print_msg(f"    from DB:        {len(surface.get('from_db', []))}")
        print_msg(f"    from scope:     {len(surface.get('from_scope', []))}")
        print_msg(f"    from world_model: {len(surface.get('from_world_model', []))}")

        for it in result.get("history", []):
            print_msg(
                f"  Iter {it['iteration']}: "
                f"{it['seeds_processed']} seeds, "
                f"+{it['entities_discovered']} entities, "
                f"+{len(it['new_assets'])} new assets"
            )

        if auto_scan and surface.get("from_scope"):
            new_ips = [
                e
                for e in surface["from_scope"]
                if not e.startswith("*")
                and not any(c.isalpha() for c in e.replace(".", "").replace("/", "").replace(":", ""))
            ]
            if new_ips:
                print_msg(f"\n{_yellow('Auto-scan:')} {len(new_ips)} new IPs for lazynmap")
                for ip in new_ips[:10]:
                    shell = self._resolve_shell()
                    if shell:
                        shell.onecmd(f"set rhost {ip}")
                        shell.onecmd("lazynmap --quick")
                        print_msg(f"  Scanned: {ip}")

        print_msg(f"\nReview with: {_green('estorides_surface')} and {_green('scope')}")

    # ------------------------------------------------------------------
    # estorides_surface
    # ------------------------------------------------------------------

    @cmd2.with_category(recon_category)
    def do_estorides_surface(self, line: str) -> None:
        """Show the combined active + passive attack surface.

        Aggregates targets from:
          - LazyOwn database (lazyown.db hosts table)
          - LazyOwn scope (payload.json)
          - LazyOwn world model (sessions/world_model.json)
          - Estorides case store (estorides_cases.sqlite)
          - Estorides STIX bundles

        Usage:
            estorides_surface [--json] [--export <path>]

        Options:
            --json          Output as JSON
            --export <path> Export combined surface to JSON file

        Examples:
            estorides_surface
            estorides_surface --json
            estorides_surface --export sessions/combined_surface.json
        """
        args = line.strip().split()
        output_json = False
        export_path: str | None = None

        i = 0
        while i < len(args):
            if args[i] == "--json":
                output_json = True
                i += 1
            elif args[i] == "--export" and i + 1 < len(args):
                export_path = args[i + 1]
                i += 2
            else:
                i += 1

        bridge = EstoridesToLazyOwnBridge()
        surface = bridge.get_combined_surface()

        estorides_entities: dict[str, list[str]] = {}
        if self._check_estorides():
            reader = EstoridesCaseReader()
            if reader.available:
                entities = reader.get_host_entities()
                for ent in entities:
                    estorides_entities.setdefault(ent.entity_type, []).append(ent.value)
                reader.close()

            parser = EstoridesStixParser()
            if parser.available:
                stix_by_type = parser.parse_by_type()
                for etype, values in sorted(stix_by_type.items()):
                    existing = set(estorides_entities.get(etype, []))
                    existing.update(values)
                    estorides_entities[etype] = sorted(existing)

        all_assets: set[str] = set()
        for lst in surface.values():
            if isinstance(lst, list):
                all_assets.update(lst)
        for vals in estorides_entities.values():
            all_assets.update(vals)

        result = {
            "generated_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
            "total_unique_assets": len(all_assets),
            "lazyown": {
                "db_hosts": len(surface.get("from_db", [])),
                "scope_entries": len(surface.get("from_scope", [])),
                "world_model_hosts": len(surface.get("from_world_model", [])),
            },
            "estorides": {k: len(v) for k, v in sorted(estorides_entities.items())},
            "all_assets": sorted(all_assets),
        }

        if output_json or export_path:
            json_output = json.dumps(result, indent=2, ensure_ascii=False)
            if output_json:
                print_msg(json_output)
            if export_path:
                with open(export_path, "w", encoding="utf-8") as fh:
                    fh.write(json_output)
                print_msg(f"Exported to {export_path}")
            return

        print_msg(f"\n{_green('Combined Attack Surface')}")
        print_msg(f"  Total unique assets: {result['total_unique_assets']}")
        print_msg(f"\n  {_yellow('LazyOwn (active):')}")
        print_msg(f"    DB hosts:          {result['lazyown']['db_hosts']}")
        print_msg(f"    Scope entries:     {result['lazyown']['scope_entries']}")
        print_msg(f"    World model hosts: {result['lazyown']['world_model_hosts']}")

        if surface.get("from_scope"):
            print_msg(f"\n  {_yellow('Scope entries:')}")
            for e in surface["from_scope"][:15]:
                print_msg(f"    {e}")
            if len(surface["from_scope"]) > 15:
                print_msg(f"    ... and {len(surface['from_scope']) - 15} more")

        if self._check_estorides() and estorides_entities:
            print_msg(f"\n  {_yellow('Estorides (passive):')}")
            for etype in sorted(estorides_entities):
                vals = estorides_entities[etype]
                print_msg(f"    {etype:<12} ({len(vals)}): {', '.join(vals[:5])}")
                if len(vals) > 5:
                    print_msg(f"           ... and {len(vals) - 5} more")

        print_msg(f"\nAdd to scope: {_green('scope add <asset>')}")
        print_msg(f"Scan new IPs: {_green('lazynmap <ip>')}")
        print_msg(f"Run loop:     {_green('estorides_loop')}")
