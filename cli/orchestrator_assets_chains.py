"""Chains, BOFs and Triggers tabs for the orchestrator console."""

from __future__ import annotations

import logging
from pathlib import Path

from rich.text import Text
from textual.widgets import DataTable, Static

from cli.tui_forms import YamlEditorModal

log = logging.getLogger(__name__)


class ChainBofTriggerMixin:
    """Tab controllers for Chains, BOFs and Triggers."""

    def _chains_dir(self):
        """Chain file root (overrideable for sandboxed tests)."""
        if self._chains_dir_override is not None:
            return self._chains_dir_override
        from modules.chain_registry import CHAINS_DIR

        return CHAINS_DIR

    def _bofs_dir(self) -> Path:
        """BOF configuration root (overrideable for sandboxed tests)."""
        if self._bofs_dir_override is not None:
            return self._bofs_dir_override
        from modules.bof_admin import BOFS_DIR

        return BOFS_DIR

    def bof_rows(self) -> list[dict]:
        """Return one row per BOF YAML configuration file, invalid ones included."""
        from modules.bof_admin import scan_bofs

        try:
            entries = scan_bofs(self._bofs_dir())
        except Exception:
            return []
        return [
            {
                "file": entry.file,
                "path": entry.path,
                "name": entry.name,
                "client": entry.client,
                "platform": entry.platform,
                "category": entry.category,
                "artifact": entry.artifact,
                "staged": entry.staged,
                "valid": entry.valid,
                "error": entry.error,
            }
            for entry in entries
        ]

    def bof_preview(self, filename: str, limit: int = 18) -> str:
        """Return a bounded YAML preview for one BOF file."""
        from modules.bof_admin import preview_bof

        row = next((item for item in self.bof_rows() if item["file"] == filename), None)
        if row is None:
            return "bof not found"
        return preview_bof(row["path"], limit=limit)

    def create_bof_file(
        self,
        filename: str,
        name: str = "",
        description: str = "",
        client: str = "blacksandbeacon",
    ) -> str:
        """Create one BOF YAML and repaint the table."""
        from modules.bof_admin import create_bof

        path = create_bof(
            filename,
            name=name,
            description=description,
            client=client or "blacksandbeacon",
            directory=self._bofs_dir(),
        )
        self._refresh_bofs()
        return str(path)

    def save_bof_text(self, filename: str, text: str) -> bool:
        """Validate and persist raw YAML edited by the operator."""
        from modules.bof_admin import save_bof_yaml

        try:
            save_bof_yaml(filename, text, directory=self._bofs_dir())
        except (OSError, ValueError) as exc:
            self.notify(f"bof not saved: {exc}", severity="error")
            return False
        self._refresh_bofs()
        return True

    def delete_bof_file(self, filename: str) -> bool:
        """Delete one BOF YAML after the operator confirms."""
        from modules.bof_admin import delete_bof

        removed = delete_bof(filename, directory=self._bofs_dir())
        self._refresh_bofs()
        return bool(removed)

    def stage_bof_file(self, filename: str) -> bool:
        """Stage the compiled artifact of one BOF for beacon delivery."""
        from modules.bof_delivery import stage_bof

        stem = str(filename or "").rsplit(".", 1)[0]
        try:
            staged = stage_bof(stem)
        except (KeyError, ValueError) as exc:
            self.notify(f"bof not staged: {exc}", severity="error")
            return False
        if staged is None:
            self.notify(
                f"no compiled artifact for {stem}: set client_artifact to a repo-relative or absolute .o path",
                severity="warning",
            )
            return False
        self._refresh_bofs()
        self.notify(f"staged {stem}", severity="information")
        return True

    def _refresh_bofs(self) -> None:
        """Render the BOF table with per-file contract state."""
        try:
            table = self.query_one("#bofs-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("bof", "client", "platform", "category", "artifact", "staged", "status")
        for row in self.bof_rows():
            state = "ok" if row["valid"] else f"invalid ({row['error'][:40]})"
            table.add_row(
                row["file"],
                row["client"],
                row["platform"],
                row["category"],
                row["artifact"][:44],
                "yes" if row["staged"] else "no",
                state,
                key=row["file"],
            )
        self._update_bofs_detail(self._selected_row("bofs-table"))

    def _update_bofs_detail(self, filename: str) -> None:
        """Show the selected BOF YAML in the detail pane."""
        try:
            panel = self.query_one("#bofs-detail", Static)
        except Exception:
            return
        if not filename:
            panel.update("select a BOF to preview it")
            return
        row = next((item for item in self.bof_rows() if item["file"] == filename), None)
        header = (
            f"{filename}  client={row['client']}  platform={row['platform']}  staged={row['staged']}"
            if row
            else filename
        )
        panel.update(Text(f"{header}\n{self.bof_preview(filename)}"))

    def _edit_bof(self, filename: str) -> None:
        """Open the raw YAML editor for one BOF file."""
        from modules.bof_admin import validate_bof

        row = next((item for item in self.bof_rows() if item["file"] == filename), None)
        if row is None:
            return
        try:
            text = Path(row["path"]).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.notify(f"bof unreadable: {exc}", severity="error")
            return

        def _validate(raw: str) -> None:
            import yaml as _yaml

            try:
                data = _yaml.safe_load(raw)
            except Exception as exc:
                raise ValueError(f"invalid YAML: {exc}") from exc
            errors = validate_bof(data)
            if errors:
                raise ValueError("; ".join(errors))

        def _saved(raw: str | None) -> None:
            if raw is not None:
                self.save_bof_text(filename, raw)

        self.push_screen(YamlEditorModal(f"Edit {filename}", text, validator=_validate), _saved)

    def chain_rows(self) -> list[dict]:
        """Return one row per chain file, including disabled ones."""
        from modules.chain_registry import scan_all

        try:
            return scan_all(self._chains_dir())
        except Exception:
            return []

    def chain_steps_preview(self, name: str, limit: int = 10) -> str:
        """Return the resolved step lines of a chain for the detail pane."""
        from modules.chain_registry import get

        try:
            chain = get(name, self._chains_dir())
        except Exception:
            return "chain registry unavailable"
        if chain is None:
            return "chain not found or disabled"
        lines = [f"{i}. {step.run}" for i, step in enumerate(chain.steps[:limit], 1)]
        if len(chain.steps) > limit:
            lines.append(f"... +{len(chain.steps) - limit} more")
        lines.append("")
        lines.append(f"run: apt_chain {chain.name} <target>")
        return "\n".join(lines)

    def toggle_chain(self, name: str) -> bool:
        """Flip a chain's enabled flag in its YAML file."""
        from modules.chain_registry import scan_all, set_enabled

        current = next((row for row in scan_all(self._chains_dir()) if row["name"] == name), None)
        if current is None:
            return False
        ok = set_enabled(name, not current["enabled"], self._chains_dir())
        self._refresh_chains()
        return bool(ok)

    def generate_chain(self, playbook_key: str) -> str:
        """Generate chains/apt_<slug>.yaml from a playbook engine key."""
        from modules.apt_playbooks import AptPlaybookEngine
        from modules.chain_registry import generate_for_playbook

        key = (playbook_key or "").strip()
        engine = AptPlaybookEngine(playbook_dir=str(self._playbooks_dir()))
        playbook = engine.get(key)
        if playbook is None:
            return ""
        path = generate_for_playbook(key, apt_display=playbook.apt_name, chains_dir=self._chains_dir())
        self._refresh_chains()
        return str(path)

    def remove_chain(self, name: str) -> bool:
        """Delete a chain file unless others extend it or it is the base.

        Returns False (refusing loudly) for the base ``apt_chain`` and
        for any parent with children — edit or disable those instead.
        """
        from modules.chain_registry import scan_all

        if name == "apt_chain":
            return False
        try:
            rows = scan_all(self._chains_dir())
        except Exception:
            return False
        if any(row.get("extends") == name for row in rows):
            return False
        target = next((row for row in rows if row["name"] == name), None)
        if target is None:
            return False
        try:
            Path(target["source"]).unlink()
        except OSError:
            return False
        self._refresh_chains()
        return True

    def _refresh_chains(self) -> None:
        """Render the chains table with per-file state."""
        try:
            table = self.query_one("#chains-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("chain", "enabled", "steps", "playbook", "extends", "description")
        for row in self.chain_rows():
            state = "on" if row["enabled"] else "off"
            if not row.get("valid", True):
                state = f"off ({row.get('error', 'invalid')[:40]})"
            table.add_row(
                row["name"],
                state,
                str(row.get("steps", "")),
                str(row.get("playbook", "")),
                str(row.get("extends", "")),
                str(row.get("description", ""))[:60],
                key=row["name"],
            )
        self._update_chains_detail(self._selected_row("chains-table"))

    def _update_chains_detail(self, name: str) -> None:
        """Show the selected chain's steps in the detail pane."""
        try:
            self.query_one("#chains-detail", Static).update(self.chain_steps_preview(name) if name else "")
        except Exception as exc:
            log.debug("chains detail refresh skipped: %s", exc)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        """Refresh the detail pane when the cursor moves."""
        try:
            control_id = event.control.id
        except Exception:
            return
        try:
            key = event.row_key
            value = str(key.value or "")
        except Exception:
            return
        if control_id == "chains-table":
            self._update_chains_detail(value)
        elif control_id == "profiles-table":
            self._update_profile_detail(value)
        elif control_id == "playbooks-table":
            self._update_playbooks_detail(value)
        elif control_id == "gyms-table":
            self._update_gyms_detail(value)
        elif control_id == "bofs-table":
            self._update_bofs_detail(value)

    def _refresh_triggers(self) -> None:
        """Render scheduler triggers from the persistent store."""
        from modules.trigger_policy import export_store

        try:
            table = self.query_one("#triggers-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("id", "kind", "every_sec", "enabled", "arg")
        for item in export_store():
            table.add_row(
                str(item.get("id", "")),
                str(item.get("kind", "")),
                str(item.get("every_sec", 0)),
                "on" if item.get("enabled") else "off",
                str(item.get("arg", "")),
                key=str(item.get("id", "")),
            )
        self._update_trigger_detail()

    def seed_triggers_from_yaml(self) -> dict:
        """Seed triggers from config/orchestrator.yaml into the store."""
        from modules.loop_triggers import TriggerStore
        from modules.trigger_policy import read_policy, seed_store

        policy = read_policy()
        seeds = policy.get("seeds") or []
        result = seed_store(policy=seeds, store=TriggerStore(""))
        self._refresh_triggers()
        return {"seeds": len(seeds), **result}

    def _update_trigger_detail(self) -> None:
        """Show a summary of the declarative seed policy."""
        from modules.loop_triggers import TriggerStore
        from modules.trigger_policy import read_policy

        try:
            panel = self.query_one("#triggers-detail", Static)
        except Exception:
            return
        policy = read_policy()
        seeds = policy.get("seeds") or []
        on = sum(1 for item in seeds if item["enabled"])
        runtime = len(TriggerStore("").list())
        panel.update(
            Text(
                f"YAML seeds: {len(seeds)} ({on} on) | runtime: {runtime} | use [s] or actions to seed/toggle/add/remove"
            )
        )

    def toggle_trigger(self, trigger_id: int) -> bool:
        """Flip one trigger's enabled flag in the store."""
        from modules.loop_triggers import TriggerStore
        from modules.trigger_policy import export_store

        enabled = any(int(item.get("id", 0)) == int(trigger_id) and item.get("enabled") for item in export_store())
        changed = TriggerStore("").set_enabled(trigger_id, not enabled)
        self._refresh_triggers()
        return changed

    def remove_trigger(self, trigger_id: int) -> bool:
        """Delete one trigger from the store."""
        from modules.loop_triggers import TriggerStore

        removed = TriggerStore("").remove(trigger_id)
        self._refresh_triggers()
        return removed

    def add_trigger(self, kind: str, every_sec: str = "", arg: str = "") -> dict:
        """Add a scheduler trigger entered from the picker form."""
        from modules.loop_triggers import TriggerStore

        try:
            every = float(every_sec)
        except (TypeError, ValueError):
            every = 0.0
        item = TriggerStore("").add(kind, arg=(arg or "")[:300], every_sec=every)
        self._refresh_triggers()
        return item

    def trigger_kind_options(self) -> list[tuple[str, str]]:
        """Return selectable trigger kinds for the add form."""
        from modules.loop_triggers import TRIGGER_KINDS

        return [(kind, kind) for kind in TRIGGER_KINDS]
