"""Beacon loop actions tab for the orchestrator console.

Edits the editable YAML action ladder (``config/beacon_loop.yaml``) through
:mod:`modules.beacon_loop_actions`, the same store the Flask loop
configurator and the beacon planner consume.
"""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.widgets import DataTable, Static


class BeaconLoopActionsMixin:
    """Tab controller for the editable beacon_loop action ladder."""

    def beacon_action_rows(self) -> list[dict[str, Any]]:
        """Return one row per configured action across platforms and phases."""
        from modules import beacon_loop_actions

        rows: list[dict[str, Any]] = []
        try:
            catalogue = beacon_loop_actions.catalogue()
        except Exception:
            return rows
        phases = list(catalogue.get("phases") or [])
        platforms = catalogue.get("platforms") or {}
        for platform in ("linux", "windows"):
            block = platforms.get(platform) or {}
            for phase in phases:
                for index, command in enumerate(block.get(phase, []) or []):
                    rows.append(
                        {
                            "key": f"{platform}|{phase}|{index}",
                            "platform": platform,
                            "phase": phase,
                            "index": index,
                            "command": command,
                        }
                    )
        return rows

    def beacon_actions_catalogue(self) -> dict[str, Any]:
        """Return the current action catalogue (or an error shape)."""
        from modules import beacon_loop_actions

        try:
            return beacon_loop_actions.catalogue()
        except Exception as exc:
            return {"schema": "beacon-loop-actions/v1", "error": str(exc)[:200], "platforms": {}}

    def beacon_action_row(self, key: str) -> dict[str, Any] | None:
        """Return one row mapping by its ``platform|phase|index`` key."""
        return next((row for row in self.beacon_action_rows() if row["key"] == key), None)

    def add_beacon_action(self, platform: str, phase: str, command: str) -> dict[str, Any] | None:
        """Append one validated action and repaint the table."""
        from modules import beacon_loop_actions

        try:
            catalogue = beacon_loop_actions.add_action(platform, phase, command)
        except (KeyError, ValueError) as exc:
            self.notify(f"beacon action not added: {exc}", severity="error")
            return None
        self._refresh_beacon_actions()
        self.notify(f"beacon action added to {platform}.{phase}", severity="information")
        return catalogue

    def update_beacon_action(
        self, platform: str, phase: str, index: int, command: str
    ) -> dict[str, Any] | None:
        """Replace one action by index and repaint the table."""
        from modules import beacon_loop_actions

        try:
            catalogue = beacon_loop_actions.update_action(platform, phase, index, command)
        except (KeyError, ValueError) as exc:
            self.notify(f"beacon action not updated: {exc}", severity="error")
            return None
        self._refresh_beacon_actions()
        self.notify(f"beacon action {platform}.{phase}#{index} updated", severity="information")
        return catalogue

    def remove_beacon_action(self, platform: str, phase: str, index: int) -> dict[str, Any] | None:
        """Remove one action by index and repaint the table."""
        from modules import beacon_loop_actions

        try:
            catalogue = beacon_loop_actions.remove_action(platform, phase, index)
        except (KeyError, ValueError) as exc:
            self.notify(f"beacon action not removed: {exc}", severity="error")
            return None
        self._refresh_beacon_actions()
        self.notify(f"beacon action {platform}.{phase}#{index} removed", severity="information")
        return catalogue

    def _add_beacon_action_dialog(self) -> None:
        """Open the add-action form and persist the new action."""
        from cli.tui_forms import FormModal

        def _done(values: dict[str, str] | None) -> None:
            if not values:
                return
            platform = str(values.get("platform", "") or "").strip().lower()
            phase = str(values.get("phase", "") or "").strip().lower()
            command = str(values.get("command", "") or "").strip()
            if platform and phase and command:
                self.add_beacon_action(platform, phase, command)

        self.push_screen(
            FormModal(
                "Add beacon loop action",
                [
                    ("platform", "Platform (linux|windows)", "windows"),
                    ("phase", "Phase (awareness|discovery|privesc|docker_escape|exfil|persistence)", "privesc"),
                    ("command", "Action (capability prefix or read-only shell)", "bof:probofs_iat_resolve"),
                ],
                defaults={"platform": "windows", "phase": "privesc"},
            ),
            _done,
        )

    def _edit_beacon_action_dialog(self) -> None:
        """Open the edit form for the selected action row."""
        from cli.tui_forms import FormModal

        key = self._selected_row("beacon-actions-table")
        row = self.beacon_action_row(key)
        if row is None:
            self.notify("select a beacon action row first", severity="warning")
            return

        def _done(values: dict[str, str] | None) -> None:
            if not values:
                return
            command = str(values.get("command", "") or "").strip()
            if command:
                self.update_beacon_action(row["platform"], row["phase"], int(row["index"]), command)

        self.push_screen(
            FormModal(
                f"Edit {row['platform']}.{row['phase']}#{row['index']}",
                [("command", "Action", str(row["command"]))],
                defaults={"command": str(row["command"])},
            ),
            _done,
        )

    def _delete_beacon_action_dialog(self) -> None:
        """Confirm and remove the selected action row."""
        from cli.tui_forms import ConfirmModal

        key = self._selected_row("beacon-actions-table")
        row = self.beacon_action_row(key)
        if row is None:
            self.notify("select a beacon action row first", severity="warning")
            return

        def _confirmed(answer: bool | None) -> None:
            if answer:
                self.remove_beacon_action(row["platform"], row["phase"], int(row["index"]))

        self.push_screen(
            ConfirmModal(
                f"Remove {row['platform']}.{row['phase']}#{row['index']}?",
                f"{row['command']} is removed from config/beacon_loop.yaml.",
            ),
            _confirmed,
        )

    def _refresh_beacon_actions(self) -> None:
        """Render the editable beacon loop action ladder."""
        try:
            table = self.query_one("#beacon-actions-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("platform", "phase", "#", "command")
        for row in self.beacon_action_rows():
            table.add_row(
                str(row["platform"]),
                str(row["phase"]),
                str(row["index"]),
                str(row["command"]),
                key=str(row["key"]),
            )
        self._update_beacon_actions_detail(self._selected_row("beacon-actions-table"))

    def _update_beacon_actions_detail(self, key: str) -> None:
        """Show the selected action in the detail pane."""
        try:
            panel = self.query_one("#beacon-actions-detail", Static)
        except Exception:
            return
        row = self.beacon_action_row(key) if key else None
        if row is None:
            catalogue = self.beacon_actions_catalogue()
            error = str(catalogue.get("error") or "")
            hint = (
                "select a beacon action to view it; a adds, e edits, d removes "
                "(config/beacon_loop.yaml)"
            )
            panel.update(Text(f"{hint}\n{error}" if error else hint))
            return
        panel.update(
            Text(
                f"{row['platform']} / {row['phase']} / #{row['index']}\n{row['command']}"
            )
        )
