"""Playbooks, Gyms and Profiles tabs for the orchestrator console."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual.widgets import DataTable, Static

from cli.tui_forms import YamlEditorModal


class PlaybookGymProfileMixin:
    """Tab controllers for Playbooks, Gyms and Profiles."""

    def _playbooks_dir(self) -> Path:
        """Playbook file root (overrideable for sandboxed tests)."""
        if self._playbooks_dir_override is not None:
            return self._playbooks_dir_override
        from modules.playbook_admin import PLAYBOOKS_DIR

        return PLAYBOOKS_DIR

    def playbook_rows(self) -> list[dict]:
        """Return one row per playbook file, including invalid ones."""
        from modules.playbook_admin import scan_playbooks

        try:
            entries = scan_playbooks(self._playbooks_dir())
        except Exception:
            return []
        return [
            {
                "file": entry.file,
                "path": entry.path,
                "name": entry.name,
                "kind": entry.kind,
                "steps": entry.steps,
                "phases": entry.phases,
                "platforms": ",".join(entry.platforms),
                "description": entry.description,
                "valid": entry.valid,
                "error": entry.error,
            }
            for entry in entries
        ]

    def playbook_preview(self, filename: str, limit: int = 18) -> str:
        """Return a bounded YAML preview for one playbook file."""
        from modules.playbook_admin import preview_playbook

        row = next((item for item in self.playbook_rows() if item["file"] == filename), None)
        if row is None:
            return "playbook not found"
        return preview_playbook(row["path"], limit=limit)

    def create_playbook_file(
        self,
        filename: str,
        name: str = "",
        description: str = "",
        platforms: str = "linux",
    ) -> str:
        """Create one playbook YAML and repaint the table."""
        from modules.playbook_admin import create_playbook

        platform_list = [part.strip() for part in str(platforms).split(",") if part.strip()]
        path = create_playbook(
            filename,
            name=name,
            description=description,
            platforms=platform_list or ["linux"],
            directory=self._playbooks_dir(),
        )
        self._refresh_playbooks()
        return str(path)

    def save_playbook_text(self, filename: str, text: str) -> bool:
        """Validate and persist raw YAML edited by the operator."""
        from modules.playbook_admin import save_playbook_yaml

        try:
            save_playbook_yaml(filename, text, directory=self._playbooks_dir())
        except (OSError, ValueError) as exc:
            self.notify(f"playbook not saved: {exc}", severity="error")
            return False
        self._refresh_playbooks()
        return True

    def delete_playbook_file(self, filename: str) -> bool:
        """Delete one playbook YAML after the operator confirms."""
        from modules.playbook_admin import delete_playbook

        removed = delete_playbook(filename, directory=self._playbooks_dir())
        self._refresh_playbooks()
        return bool(removed)

    def playbook_candidates(self) -> list[tuple[str, str]]:
        """Return ``(engine_key, summary)`` pairs for chain generation."""
        from modules.apt_playbooks import AptPlaybookEngine

        try:
            engine = AptPlaybookEngine(playbook_dir=str(self._playbooks_dir()))
            entries = engine.list_playbooks()
        except Exception:
            return []
        return [
            (
                str(entry.get("apt_name", "")).lower().replace(" ", "_"),
                f"{entry.get('phases', 0)} phases, {entry.get('atomic_tests', 0)} tests",
            )
            for entry in entries
            if entry.get("apt_name")
        ]

    def _refresh_playbooks(self) -> None:
        """Render the playbook table with per-file state."""
        try:
            table = self.query_one("#playbooks-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("file", "name", "kind", "steps", "phases", "platforms", "status")
        for row in self.playbook_rows():
            state = "ok" if row["valid"] else f"invalid ({row['error'][:40]})"
            table.add_row(
                row["file"],
                row["name"],
                row["kind"],
                str(row["steps"]),
                str(row["phases"]),
                row["platforms"],
                state,
                key=row["file"],
            )
        self._update_playbooks_detail(self._selected_row("playbooks-table"))

    def _update_playbooks_detail(self, filename: str) -> None:
        """Show the selected playbook YAML in the detail pane."""
        try:
            panel = self.query_one("#playbooks-detail", Static)
        except Exception:
            return
        if not filename:
            panel.update("select a playbook to preview it")
            return
        row = next((item for item in self.playbook_rows() if item["file"] == filename), None)
        header = f"{filename}  [{row['kind']}]  {row['steps']} step(s)" if row else filename
        panel.update(Text(f"{header}\n{self.playbook_preview(filename)}"))

    def _edit_playbook(self, filename: str) -> None:
        """Open the raw YAML editor for one playbook file."""
        from modules.playbook_admin import validate_playbook

        row = next((item for item in self.playbook_rows() if item["file"] == filename), None)
        if row is None:
            return
        try:
            text = Path(row["path"]).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.notify(f"playbook unreadable: {exc}", severity="error")
            return

        def _validate(raw: str) -> None:
            import yaml as _yaml

            try:
                data = _yaml.safe_load(raw)
            except Exception as exc:
                raise ValueError(f"invalid YAML: {exc}") from exc
            errors = validate_playbook(data)
            if errors:
                raise ValueError("; ".join(errors))

        def _saved(raw: str | None) -> None:
            if raw is not None:
                self.save_playbook_text(filename, raw)

        self.push_screen(YamlEditorModal(f"Edit {filename}", text, validator=_validate), _saved)

    def gym_rows(self) -> list[dict]:
        """Return one row per gym definition with its active-run count."""
        from modules.gym_registry import scan_definitions
        from modules.redteam_gym import get_active_challenges

        try:
            definitions = scan_definitions()
            active = get_active_challenges()
        except Exception:
            return []
        by_gym: dict[str, list[dict]] = {}
        for run in active:
            by_gym.setdefault(str(run.get("challenge_id", "")), []).append(run)
        rows: list[dict] = []
        for entry in definitions:
            gym_id = str(entry.get("id", ""))
            runs = by_gym.get(gym_id, [])
            rows.append(
                {
                    "id": gym_id,
                    "file": entry.get("file", ""),
                    "path": entry.get("path", ""),
                    "name": entry.get("name", gym_id),
                    "difficulty": entry.get("difficulty", ""),
                    "scenario": entry.get("scenario", ""),
                    "chain": entry.get("chain", ""),
                    "max_points": entry.get("max_points", 0),
                    "phases": entry.get("phases", []),
                    "objective": entry.get("objective", ""),
                    "valid": entry.get("valid", True),
                    "error": entry.get("error", ""),
                    "runs": runs,
                    "active": len(runs),
                }
            )
        return rows

    def gym_preview(self, gym_id: str, limit: int = 16) -> str:
        """Return a bounded YAML preview for one gym definition."""
        from modules.gym_registry import definition_path

        try:
            path = definition_path(gym_id)
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, ValueError) as exc:
            return f"unreadable: {exc}"
        shown = lines[: max(0, limit)]
        if len(lines) > len(shown):
            shown.append(f"... +{len(lines) - len(shown)} more line(s)")
        return "\n".join(shown)

    def _refresh_gyms(self) -> None:
        """Render the gym catalogue and its persistent active runs."""
        try:
            table = self.query_one("#gyms-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("gym", "name", "difficulty", "scenario", "active", "max points", "status")
        for row in self.gym_rows():
            state = "ok" if row["valid"] else f"invalid ({row['error'][:36]})"
            table.add_row(
                row["id"],
                row["name"],
                row["difficulty"],
                row["scenario"],
                str(row["active"]),
                str(row["max_points"]),
                state,
                key=row["id"],
            )
        self._update_gyms_detail(self._selected_row("gyms-table"))

    def _update_gyms_detail(self, gym_id: str) -> None:
        """Show definition metadata and every active run for one gym."""
        try:
            panel = self.query_one("#gyms-detail", Static)
        except Exception:
            return
        if not gym_id:
            panel.update("select a gym to preview its state")
            return
        row = next((item for item in self.gym_rows() if item["id"] == gym_id), None)
        if row is None:
            panel.update("gym not found")
            return
        lines = [
            f"{row['id']}  [{row['difficulty']}]  scenario={row['scenario']}  max={row['max_points']}",
            f"objective: {row['objective']}",
            f"phases: {', '.join(row['phases'])}  chain: {row['chain'] or '-'}",
        ]
        if row["active"]:
            lines.append(f"active runs ({row['active']}):")
            for run in row["runs"]:
                lines.append(
                    f"  {run.get('run_id', '')}  operator={run.get('operator', '')}  "
                    f"elapsed={run.get('elapsed_seconds', 0)}s  target={run.get('target', '') or '-'}"
                )
        else:
            lines.append("active runs: none (space starts this gym)")
        if not row["valid"]:
            lines.append(f"invalid: {row['error']}")
        lines.extend(["---", self.gym_preview(gym_id)])
        panel.update("\n".join(lines))

    def start_gym(self, gym_id: str, target: str = "") -> dict:
        """Start one gym and repaint the table."""
        from modules.redteam_gym import start_challenge

        result = start_challenge(gym_id, target=target)
        self._refresh_gyms()
        return result

    def stop_gym(self, selector: str = "") -> dict:
        """Stop one gym (or every gym when selector is empty) and repaint."""
        from modules.redteam_gym import stop_challenges

        result = stop_challenges(selector)
        self._refresh_gyms()
        return result

    def toggle_gym(self, gym_id: str) -> dict:
        """Start the selected gym, or stop its active runs when already active."""
        runs = [run for run in self.gym_rows() if run["id"] == gym_id]
        if runs and runs[0]["active"]:
            return self.stop_gym(gym_id)
        target = str(self._load_payload().get("rhost", "") or "")
        return self.start_gym(gym_id, target=target)

    def _edit_gym(self, gym_id: str) -> None:
        """Open the raw YAML editor for one gym definition."""
        from modules.gym_registry import definition_path, validate_definition

        try:
            text = definition_path(gym_id).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError) as exc:
            self.notify(f"gym unreadable: {exc}", severity="error")
            return

        def _validate(raw: str) -> None:
            import yaml as _yaml

            try:
                data = _yaml.safe_load(raw)
            except Exception as exc:
                raise ValueError(f"invalid YAML: {exc}") from exc
            errors = validate_definition(data, filename=gym_id)
            if errors:
                raise ValueError("; ".join(errors))

        def _saved(raw: str | None) -> None:
            if raw is None:
                return
            from modules.redteam_gym import save_gym_yaml

            result = save_gym_yaml(gym_id, raw)
            if not result.get("success"):
                self.notify(f"gym not saved: {result.get('error', '')}", severity="error")
                return
            self._refresh_gyms()

        self.push_screen(YamlEditorModal(f"Edit {gym_id}.yaml", text, validator=_validate), _saved)

    def profile_rows(self) -> list[dict]:
        """Return one row per orchestrator profile with the active marker."""
        from modules import orchestrator_config as config

        try:
            available = config.profiles()
            active = config.active_profile()
        except Exception:
            return []
        rows: list[dict] = []
        for name, data in available.items():
            limits = dict(data.get("limits") or {})
            rows.append(
                {
                    "name": name,
                    "active": name == active,
                    "chain": str(data.get("chain", "")),
                    "playbook": str(data.get("playbook", "")),
                    "rounds": limits.get("rounds", ""),
                    "workers": limits.get("workers", ""),
                    "description": str(data.get("description", "")),
                }
            )
        return sorted(rows, key=lambda row: (not row["active"], row["name"]))

    def activate_profile(self, name: str) -> bool:
        """Persist one profile as active and repaint the profile table."""
        from modules import orchestrator_config as config

        try:
            config.set_profile(name)
        except KeyError:
            return False
        self._refresh_profiles()
        return True

    def _refresh_profiles(self) -> None:
        """Render every profile and highlight the active one."""
        try:
            table = self.query_one("#profiles-table", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        table.add_columns("profile", "active", "chain", "playbook", "rounds", "workers", "description")
        for row in self.profile_rows():
            table.add_row(
                row["name"],
                "yes" if row["active"] else "",
                row["chain"],
                row["playbook"],
                str(row["rounds"]),
                str(row["workers"]),
                row["description"][:60],
                key=row["name"],
            )
        self._update_profile_detail(self._selected_row("profiles-table"))

    def _update_profile_detail(self, name: str) -> None:
        """Show limits and budgets for the selected profile."""
        try:
            panel = self.query_one("#profiles-detail", Static)
        except Exception:
            return
        if not name:
            panel.update("select a profile to activate it")
            return
        from modules import orchestrator_config as config

        try:
            profile = config.profile_config(name)
        except Exception:
            panel.update("profile unavailable")
            return
        limits = ", ".join(f"{key}={value}" for key, value in sorted((profile.get("limits") or {}).items()))
        budget = ", ".join(f"{key}={value}" for key, value in sorted((profile.get("budget") or {}).items()))
        panel.update(Text(f"{name}\nlimits: {limits}\nbudget: {budget}"))
