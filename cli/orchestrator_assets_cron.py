"""Cron administration tab for the lazy_orchestrator console."""

from __future__ import annotations

from typing import Any

from rich.text import Text


class CronTabMixin:
    """Administer persistent campaign cron jobs from the orchestrator TUI."""

    def cron_rows(self) -> list[dict[str, Any]]:
        """Return cron jobs for the table, empty on store failure."""
        try:
            from modules import campaign_cron

            return campaign_cron.list_jobs()
        except Exception:
            return []

    def _refresh_cron(self) -> None:
        """Render the cron jobs table and scheduler summary."""
        from modules import campaign_cron

        try:
            table = self.query_one("#cron-table")
        except Exception:
            return
        try:
            table.clear(columns=True)
            table.add_columns("name", "kind", "schedule", "enabled", "next_run", "last_status")
            for job in self.cron_rows():
                table.add_row(
                    str(job.get("name", "")),
                    str(job.get("kind", "")),
                    str(job.get("schedule", "")),
                    "on" if job.get("enabled") else "off",
                    str(int(float(job.get("next_run", 0.0) or 0.0))),
                    str(job.get("last_status", "") or "-"),
                    key=str(job.get("name", "")),
                )
        except Exception:
            return
        try:
            status = campaign_cron.scheduler_status()
            panel = self.query_one("#cron-detail", "Static")
        except Exception:
            return
        panel.update(
            Text(
                f"ticker: {'running' if status.get('running') else 'stopped'} "
                f"({status.get('backend') or '-'}) | jobs: {status.get('jobs', 0)} | "
                f"enabled: {status.get('enabled', 0)} | space toggles, a adds, d removes"
            )
        )

    def toggle_cron(self, name: str) -> bool:
        """Flip one cron job's enabled flag."""
        from modules import campaign_cron

        job = campaign_cron.get_job(name)
        if job is None:
            return False
        changed = campaign_cron.set_enabled(name, not bool(job.get("enabled")))
        self._refresh_cron()
        return bool(changed)

    def add_cron(
        self,
        name: str,
        schedule: str,
        kind: str = "command",
        payload: dict[str, Any] | None = None,
        misfire: str = "skip",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Create or update one cron job and refresh the table."""
        from modules import campaign_cron

        job = campaign_cron.add_job(
            name,
            schedule,
            kind=kind,
            payload=payload or {},
            enabled=enabled,
            misfire=misfire,
            created_by="lazy_orchestrator",
        )
        self._refresh_cron()
        return job

    def remove_cron(self, name: str) -> bool:
        """Delete one cron job and refresh the table."""
        from modules import campaign_cron

        removed = campaign_cron.remove_job(name)
        self._refresh_cron()
        return bool(removed)

    def run_cron(self, name: str) -> dict[str, Any]:
        """Run one cron job now and refresh the table."""
        from modules import campaign_cron

        result = campaign_cron.run_job(name)
        self._refresh_cron()
        return result

    def start_cron_scheduler(self) -> dict[str, Any]:
        """Start the campaign cron ticker and refresh the table."""
        from modules import campaign_cron

        status = campaign_cron.start_scheduler()
        self._refresh_cron()
        return status

    def stop_cron_scheduler(self) -> None:
        """Stop the campaign cron ticker and refresh the table."""
        from modules import campaign_cron

        campaign_cron.stop_scheduler()
        self._refresh_cron()


__all__ = ["CronTabMixin"]
