"""Campaign export/import commands — portable engagement packages.

Package a full campaign (database, sessions, world model, credentials,
notes, loot) into a single portable .zip file.  Import restores everything
into a new workspace so engagements can be shared, archived, or replayed.
"""

from __future__ import annotations

import json
import shlex
import shutil
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet, extract_flag
from core.safe_import import filter_columns, safe_copy_tree, safe_extract_zip
from modules.db import LazyOwnDB
from modules.world_model import read_state_dict
from utils import (
    miscellaneous_category,
    print_error,
    print_msg,
    print_warn,
)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
DB_PATH = SESSIONS_DIR / "db" / "lazyown.db"
EXPORTS_DIR = SESSIONS_DIR / "exports"

PACKAGE_VERSION = 1


class CampaignCommandSet(LazyOwnCommandSet):
    """Export and import full campaign packages as portable archives."""

    phase = "campaign"
    category = "12. Miscellaneous"

    @cmd2.with_category(miscellaneous_category)
    def do_campaign(self, line):
        """Export or import an entire campaign as a portable package.

        Usage:
            campaign export [name]     — package the current campaign
            campaign import <file>     — restore a campaign from a package
            campaign list              — list exported campaign packages
            campaign status            — show live shared campaign state
            campaign consolidate [campaign_id] [--task T] [--ml] [--max-chars N] [--json]
            campaign ml [campaign_id] [--task T] [--history N] [--max-chars N] [--json]

        ``consolidate`` aggregates tasks, findings, commands, repeated errors,
        blocked patterns, EDR/TTD and artifacts into the compact prompt block
        injected into planner/worker prompts. ``--ml`` (or ``campaign ml``)
        adds similar-campaign comparisons, trends, regressions, projections
        and threat/defense models.

        Export packages include:
          - SQLite database dump (all workspaces, hosts, services, vulns,
            creds, loot, notes)
          - sessions/ files (nmap scans, world model, objectives, events)
          - payload.json snapshot
          - campaign metadata (timestamp, operator, phase)

        Examples:
            campaign export
            campaign export htb_machine_name
            campaign import sessions/exports/htb_machine_name_20260730.zip
            campaign list
        """
        try:
            args = shlex.split(line or "")
        except ValueError as exc:
            print_error(f"campaign: {exc}")
            return
        if not args:
            print_msg("Usage: campaign [export|import|list|status|consolidate|ml] [args]")
            print_msg("Examples:")
            print_msg("  campaign export htb_machine")
            print_msg("  campaign import sessions/exports/htb_machine_20260730.zip")
            print_msg("  campaign list")
            print_msg("  campaign status")
            print_msg("  campaign consolidate camp_20261231 --ml")
            print_msg("  campaign ml camp_20261231 --history 10 --json")
            return

        action = args[0].lower()
        rest = args[1:]
        arg = rest[0] if rest else ""

        if action == "export":
            self._campaign_export(arg)
        elif action == "import":
            if not arg:
                print_error("Specify a package file to import.")
                return
            self._campaign_import(arg)
        elif action == "list":
            self._campaign_list()
        elif action == "status":
            self._campaign_status()
        elif action == "consolidate":
            self._campaign_consolidate(rest)
        elif action == "ml":
            self._campaign_ml(rest)
        else:
            print_error(f"Unknown action: {action}. Use export, import, list, status, consolidate, or ml.")

    def _parse_campaign_view_args(self, args: list[str]) -> dict:
        """Parse shared consolidator/ML flags and one optional campaign id."""
        options = {
            "campaign_id": "",
            "task_id": "",
            "as_json": False,
            "with_ml": False,
            "max_chars": 1600,
            "history": 12,
            "max_commands": 30,
            "max_errors": 12,
            "max_findings": 30,
        }
        value_flags = {
            "--campaign": "campaign_id",
            "--task": "task_id",
            "--max-chars": "max_chars",
            "--history": "history",
            "--commands": "max_commands",
            "--errors": "max_errors",
            "--findings": "max_findings",
        }
        positional: list[str] = []
        index = 0
        while index < len(args):
            token = args[index]
            if token == "--json":
                options["as_json"] = True
            elif token == "--ml":
                options["with_ml"] = True
            elif token in value_flags and index + 1 < len(args):
                key = value_flags[token]
                value: object = args[index + 1]
                if key != "campaign_id" and key != "task_id":
                    try:
                        value = int(str(args[index + 1]))
                    except ValueError as exc:
                        raise ValueError(f"{token} expects an integer") from exc
                options[key] = value
                index += 2
                continue
            elif token.startswith("--"):
                raise ValueError(f"unknown option: {token}")
            else:
                positional.append(token)
            index += 1
        if positional and not options["campaign_id"]:
            options["campaign_id"] = positional[0]
        options["max_chars"] = max(120, min(8000, int(options["max_chars"])))
        options["history"] = max(1, min(50, int(options["history"])))
        options["max_commands"] = max(1, min(200, int(options["max_commands"])))
        options["max_errors"] = max(1, min(100, int(options["max_errors"])))
        options["max_findings"] = max(1, min(200, int(options["max_findings"])))
        return options

    def _campaign_consolidate(self, args: list[str]) -> None:
        """Run the campaign consolidator and print its prompt block."""
        from modules.loop import campaign_consolidator

        try:
            options = self._parse_campaign_view_args(args)
            payload = campaign_consolidator.consolidate(
                options["campaign_id"],
                options["task_id"],
                max_commands=options["max_commands"],
                max_errors=options["max_errors"],
                max_findings=options["max_findings"],
                max_chars=options["max_chars"],
            )
            if options["campaign_id"] and not payload.get("found"):
                print_error(f"unknown campaign: {options['campaign_id']}")
                return
            if options["with_ml"]:
                try:
                    payload["ml"] = campaign_consolidator.ml_report(
                        options["campaign_id"],
                        options["task_id"],
                        history=options["history"],
                        max_chars=options["max_chars"],
                    )
                except Exception:
                    payload["ml"] = {}
        except ValueError as exc:
            print_error(f"campaign consolidate: {exc}")
            return
        except Exception as exc:
            print_error(f"campaign consolidate failed: {exc}")
            return
        if options["as_json"]:
            print(json.dumps(payload, indent=2, default=str)[:40000])
            return
        if not payload.get("found"):
            print_warn("no campaign artifacts found")
            return
        counts = payload.get("counts") or {}
        print_msg(
            f"campaign={payload.get('campaign_id') or '(latest)'} tasks={counts.get('tasks', 0)} "
            f"findings={counts.get('findings', 0)} commands={counts.get('commands', 0)} "
            f"blocked={counts.get('blocked', 0)} errors={counts.get('errors', 0)}"
        )
        print_msg("--- consolidated prompt block ---")
        print_msg(str(payload.get("prompt_context", "") or "(empty)"))
        ml = payload.get("ml") or {}
        if ml.get("prompt_context"):
            print_msg("--- ML prompt block ---")
            print_msg(str(ml.get("prompt_context")))

    def _campaign_ml(self, args: list[str]) -> None:
        """Run the campaign ML report and print its prompt block."""
        from modules.loop import campaign_consolidator

        try:
            options = self._parse_campaign_view_args(args)
            payload = campaign_consolidator.ml_report(
                options["campaign_id"],
                options["task_id"],
                history=options["history"],
                max_chars=options["max_chars"],
            )
        except ValueError as exc:
            print_error(f"campaign ml: {exc}")
            return
        except Exception as exc:
            print_error(f"campaign ml failed: {exc}")
            return
        if options["campaign_id"] and not payload.get("found"):
            print_error(f"unknown campaign: {options['campaign_id']}")
            return
        if options["as_json"]:
            print(json.dumps(payload, indent=2, default=str)[:40000])
            return
        if not payload.get("found"):
            print_warn("no campaign artifacts found")
            return
        print_msg(str(payload.get("prompt_context", "") or "(empty)"))

    def _gather_campaign_manifest(self, name: str) -> dict:
        """Build a manifest describing the current campaign state."""
        now = datetime.now(UTC).isoformat()

        db = LazyOwnDB()
        status = db.status(db.default_workspace())

        session_files: list[str] = []
        if SESSIONS_DIR.exists():
            for f in sorted(SESSIONS_DIR.rglob("*")):
                if f.is_file() and "exports" not in str(f) and "db" not in str(f):
                    session_files.append(str(f.relative_to(SESSIONS_DIR)))

        world_model = read_state_dict(SESSIONS_DIR / "world_model.json")

        payload_snapshot = {}
        payload_path = BASE_DIR / "payload.json"
        if payload_path.exists():
            try:
                payload_snapshot = json.loads(payload_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass

        return {
            "package_version": PACKAGE_VERSION,
            "name": name or "campaign",
            "exported_at": now,
            "entity_counts": status,
            "world_model_phase": world_model.get("phase", "unknown"),
            "session_files": session_files,
            "host_count": status.get("hosts", 0),
            "service_count": status.get("services", 0),
            "vuln_count": status.get("vulns", 0),
            "cred_count": status.get("creds", 0),
        }

    def _campaign_export(self, name: str):
        """Package the current campaign into a portable .zip archive."""
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

        manifest = self._gather_campaign_manifest(name)
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        safe_name = (name or "campaign").replace(" ", "_").replace("/", "_")
        archive_name = f"{safe_name}_{timestamp}.zip"
        archive_path = EXPORTS_DIR / archive_name

        print_msg(f"Packaging campaign '{safe_name}' ...")

        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, default=str))

            if DB_PATH.exists():
                zf.write(DB_PATH, "lazyown.db")
                print_msg(f"  + database ({DB_PATH.stat().st_size / 1024:.1f} KB)")

            payload_path = BASE_DIR / "payload.json"
            if payload_path.exists():
                zf.writestr(
                    "payload.json",
                    payload_path.read_text(encoding="utf-8"),
                )
                print_msg("  + payload.json")

            session_added = 0
            for rel_path in manifest.get("session_files", []):
                full_path = SESSIONS_DIR / rel_path
                if full_path.is_file():
                    arcname = f"sessions/{rel_path}"
                    zf.write(full_path, arcname)
                    session_added += 1

            if session_added:
                print_msg(f"  + {session_added} session files")

        archive_size = archive_path.stat().st_size
        print_msg(f"Campaign exported: {archive_path}")
        print_msg(f"  Size: {archive_size / 1024:.1f} KB")
        print_msg(
            f"  Hosts: {manifest['host_count']}  "
            f"Services: {manifest['service_count']}  "
            f"Vulns: {manifest['vuln_count']}  "
            f"Creds: {manifest['cred_count']}"
        )
        print_msg(f"  Share with: campaign import {archive_path}")

    def _campaign_import(self, package_path: str):
        """Restore a campaign from an exported .zip archive."""
        archive = Path(package_path)
        if not archive.is_absolute():
            archive = Path.cwd() / archive
        if not archive.exists():
            candidates = sorted(EXPORTS_DIR.glob(f"*{package_path}*"), reverse=True)
            if candidates:
                archive = candidates[0]
                print_msg(f"Found: {archive}")
            else:
                print_error(f"Package not found: {package_path}")
                print_msg("Use 'campaign list' to see available packages.")
                return

        if not archive.suffix == ".zip":
            print_error("Package must be a .zip file.")
            return

        print_msg(f"Importing campaign from: {archive.name}")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            safe_extract_zip(archive, tmp)

            manifest_path = tmp / "manifest.json"
            if not manifest_path.exists():
                print_error("Invalid package: manifest.json not found.")
                return

            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                print_error(f"Invalid manifest: {exc}")
                return

            pkg_version = manifest.get("package_version", 0)
            if pkg_version > PACKAGE_VERSION:
                print_warn(
                    f"Package version {pkg_version} is newer than this "
                    f"LazyOwn version ({PACKAGE_VERSION}). Some data may be skipped."
                )

            name = manifest.get("name", "imported")
            now = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            workspace_name = f"{name}_{now}"

            db_path = tmp / "lazyown.db"
            if db_path.exists():
                db = LazyOwnDB()
                db.workspace_create(workspace_name)
                ws = db.workspace_get(workspace_name)
                workspace_id = ws["id"] if ws else None

                import sqlite3

                try:
                    src_conn = sqlite3.connect(str(db_path))
                    src_conn.row_factory = sqlite3.Row

                    tables = ["hosts", "services", "vulns", "creds", "loot", "notes"]
                    imported = 0
                    for table in tables:
                        try:
                            rows = src_conn.execute(f"SELECT * FROM {table}").fetchall()  # nosec B608 - table from a fixed list
                        except sqlite3.OperationalError:
                            continue

                        if not rows:
                            continue

                        with db._cursor() as cur:
                            dest_columns = [info[1] for info in cur.execute(f"PRAGMA table_info({table})").fetchall()]
                        columns = filter_columns(list(rows[0].keys()), dest_columns)
                        if not columns:
                            continue
                        placeholders = ", ".join(["?" for _ in columns])
                        col_str = ", ".join(columns)

                        for row in rows:
                            values = [row[c] for c in columns]
                            if "workspace_id" in columns:
                                idx = list(columns).index("workspace_id")
                                values[idx] = workspace_id
                            if "id" in columns:
                                idx = list(columns).index("id")
                                values[idx] = None

                            with db._cursor() as cur:
                                cur.execute(  # nosec B608 - fixed table list and schema-filtered columns
                                    f"INSERT OR IGNORE INTO {table} ({col_str}) VALUES ({placeholders})",
                                    values,
                                )
                            imported += 1

                    src_conn.close()

                    if imported:
                        print_msg(f"  + {imported} database rows imported into workspace '{workspace_name}'")
                except Exception as exc:
                    print_warn(f"Database import skipped: {exc}")
            else:
                print_warn("No database found in package. Sessions only.")

            sessions_src = tmp / "sessions"
            if sessions_src.exists() and sessions_src.is_dir():
                session_imported = safe_copy_tree(sessions_src, SESSIONS_DIR)
                if session_imported:
                    print_msg(f"  + {session_imported} session files restored")

            payload_src = tmp / "payload.json"
            if payload_src.exists():
                dest = SESSIONS_DIR / f"payload_{workspace_name}.json"
                shutil.copy2(payload_src, dest)
                print_msg(f"  + payload.json snapshot saved to {dest.name}")

        print_msg(f"Campaign imported into workspace: {workspace_name}")
        print_msg(f"  Switch: db_workspace {workspace_name}")
        print_msg("  Verify: facts_show --refresh")

    def _campaign_list(self):
        """List exported campaign packages."""
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

        packages = sorted(EXPORTS_DIR.glob("*.zip"), reverse=True)
        if not packages:
            print_msg("No exported campaigns found.")
            print_msg(f"Exports directory: {EXPORTS_DIR}")
            print_msg("Use: campaign export [name]")
            return

        print_msg(f"\nExported campaigns ({len(packages)}):\n")
        for pkg in packages:
            mtime = datetime.fromtimestamp(pkg.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            size_kb = pkg.stat().st_size / 1024

            try:
                with zipfile.ZipFile(pkg, "r") as zf:
                    with zf.open("manifest.json") as mf:
                        manifest = json.loads(mf.read().decode("utf-8"))
                    name = manifest.get("name", "?")
                    hosts = manifest.get("host_count", "?")
                    phase = manifest.get("world_model_phase", "?")
            except Exception:
                name = pkg.stem
                hosts = "?"
                phase = "?"

            print_msg(f"  {pkg.name:<45} {size_kb:>6.0f} KB  {hosts} hosts  phase={phase}  {mtime}")
        print_msg("")
        print_msg("Use: campaign import <filename>")

    def _campaign_status(self):
        """Print the live shared campaign state (no export, read-only)."""
        manifest = self._gather_campaign_manifest(self.params.get("engagement_name", "campaign") or "campaign")

        print_msg(f"\n{'=' * 60}")
        print_msg(f"  CAMPAIGN STATUS: {manifest.get('name', 'campaign')}")
        print_msg(f"{'=' * 60}")
        print_msg(f"  Target      : {self.params.get('rhost', 'N/A')}")
        print_msg(f"  Domain      : {self.params.get('domain', 'N/A')}")
        print_msg(f"  Attacker    : {self.params.get('lhost', 'N/A')}:{self.params.get('lport', 'N/A')}")
        print_msg(f"  Phase       : {manifest.get('world_model_phase', 'unknown')}")
        print_msg(
            f"  Hosts: {manifest['host_count']}  "
            f"Services: {manifest['service_count']}  "
            f"Vulns: {manifest['vuln_count']}  "
            f"Creds: {manifest['cred_count']}"
        )
        print_msg(f"  Session files: {len(manifest.get('session_files', []))}")
        print_msg(f"  Exported at : {manifest.get('exported_at', 'now (live view)')}")
        print_msg(f"{'=' * 60}")
        print_msg("  Share with team: campaign export <name>  →  campaign import <file>")
        print_msg("  Operators board: collab_join  →  team_status")

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_campaign(self, line):
        """Index and query the campaign timeline spine.

        Usage:
            lazy_campaign sync [--max-sources N]   index new ledger lines
            lazy_campaign query [--host H] [--kind K] [--task T]
                                [--phase P] [--source S] [--from TS]
                                [--to TS] [--limit N] [--after SEQ]
            lazy_campaign stats                   spine counters
            lazy_campaign prune [days]            apply retention

        The spine is a read-side projection over sessions/: indexing never
        executes ledger content, commands are redacted and output is stored
        as a digest reference. Replaying a source is idempotent.
        """
        import shlex

        from modules.campaign_ledger import CampaignLedger
        from modules.campaign_store import DEFAULT_RETENTION_DAYS, CampaignStore

        args = shlex.split(line)
        action = args[0].lower() if args else "stats"
        store = CampaignStore()
        try:
            if action == "sync":
                max_sources = self._campaign_int_flag(args, "--max-sources")
                ledger = CampaignLedger(store=store)
                sources = ledger.discover()
                result = ledger.sync(sources=sources, max_sources=max_sources)
                print_msg(
                    f"campaign sync: {result.events_inserted} events, "
                    f"{result.frames_inserted} world frames, "
                    f"{result.sources_scanned} sources, {result.sources_skipped} encrypted skipped, "
                    f"{result.line_errors} bad lines"
                )
            elif action == "query":
                filters = {
                    column: value
                    for column, value in (
                        ("host", extract_flag(args, "--host")),
                        ("kind", extract_flag(args, "--kind")),
                        ("task_id", extract_flag(args, "--task")),
                        ("phase", extract_flag(args, "--phase")),
                        ("source", extract_flag(args, "--source")),
                        ("worker", extract_flag(args, "--worker")),
                        ("guard", extract_flag(args, "--guard")),
                    )
                    if value
                }
                rows = store.query(
                    from_ts=self._campaign_float_flag(args, "--from"),
                    to_ts=self._campaign_float_flag(args, "--to"),
                    after_seq=self._campaign_int_flag(args, "--after") or 0,
                    filters=filters,
                    limit=self._campaign_int_flag(args, "--limit") or 100,
                )
                for row in rows:
                    host = row.get("host") or "-"
                    task = row.get("task_id") or "-"
                    print_msg(
                        f"[{row['seq']:>5}] {row['ts']:.0f} {host:<16} {task:<7} "
                        f"{row.get('kind', '')[:18]:<18} {row.get('title', '')[:70]}"
                    )
                print_msg(f"{len(rows)} event(s)")
            elif action == "stats":
                stats = store.stats()
                print_msg(
                    f"events={stats['events']} sources={stats['sources']} "
                    f"artifacts={stats['artifacts']} world_frames={stats['world_frames']} "
                    f"span={stats['min_ts']:.0f}..{stats['max_ts']:.0f}"
                )
            elif action == "prune":
                days = int(args[1]) if len(args) > 1 and args[1].isdigit() else DEFAULT_RETENTION_DAYS
                removed = store.prune_days(days)
                print_msg(
                    f"pruned: {removed['events']} events, {removed['world_frames']} world frames (older than {days}d)"
                )
            else:
                print_error(f"Unknown action: {action}. Use sync, query, stats or prune.")
        finally:
            store.close()

    @staticmethod
    def _campaign_int_flag(args: list[str], flag: str) -> int | None:
        """Parse one integer flag, ignoring invalid values."""
        raw = extract_flag(args, flag)
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    @staticmethod
    def _campaign_float_flag(args: list[str], flag: str) -> float | None:
        """Parse one float flag, ignoring invalid values."""
        raw = extract_flag(args, flag)
        if raw is None:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_cortex(self, line):
        """Catalogue and fuse the campaign evidence into memory.

        Usage:
            lazy_cortex index [--max N]     hash, manifest and fuse
            lazy_cortex fuse               alias of index
            lazy_cortex status             manifest and spine counters
            lazy_cortex query <text>       recall campaign-scoped facts
            lazy_cortex watch [N]          repeat the index N times

        Historical artefacts are tagged prior: they are context, never
        evidence that this campaign already succeeded. Artefact content is
        untrusted and is never executed by the indexer.
        """
        import shlex

        from modules.session_cortex import SessionCortex

        args = shlex.split(line)
        action = args[0].lower() if args else "status"
        cortex = SessionCortex(max_artifacts=self._campaign_int_flag(args, "--max"))
        try:
            if action in ("index", "fuse"):
                result = cortex.index()
                print_msg(
                    f"cortex: {result.indexed} indexed, {result.changed} changed, "
                    f"{result.fused} fused, {result.ledger_events} ledger events, "
                    f"{result.skipped} skipped, {result.errors} errors"
                )
                print_msg(f"manifest: {result.manifest_path}")
            elif action == "status":
                status = cortex.status()
                print_msg(
                    f"artifacts={status['artifacts']} fused={status['fused']} prior={status['prior']} "
                    f"events={status['store']['events']} sources={status['store']['sources']}"
                )
                for kind, count in status["by_kind"].items():
                    print_msg(f"  {kind:<20} {count}")
            elif action == "query":
                query = " ".join(args[1:]).strip()
                if not query:
                    print_error("Usage: lazy_cortex query <text>")
                    return
                memory = cortex.memory()
                memory.index()
                block = memory.recall(query)
                print_msg(block or "no campaign memory matched")
            elif action == "watch":
                iterations = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
                result = cortex.watch(iterations=iterations)
                print_msg(f"cortex watch: {iterations} pass(es), last {result.changed} changed, {result.fused} fused")
            else:
                print_error(f"Unknown action: {action}. Use index, fuse, status, query or watch.")
        except KeyboardInterrupt:
            print_warn("cortex watch interrupted")
        finally:
            cortex.close()
