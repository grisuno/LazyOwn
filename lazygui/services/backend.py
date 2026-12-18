"""Backend abstraction.

Implements the Dependency-Inversion principle for the GUI: panels and windows
only depend on :class:`Backend`, never on a concrete client. Concrete
backends (``LocalPtyBackend``, ``TeamserverBackend``) translate between the
abstract contract and their respective transport.

Backends inherit from :class:`QObject` so they can emit Qt signals that
panels subscribe to. The signals always carry framework-agnostic dataclasses
from :mod:`lazygui.services.models`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from lazygui.services.models import (
    BeaconResult,
    CampaignSummary,
    DashboardPayload,
    EventRecord,
    Listener,
    LoopIntel,
    Operator,
    Session,
    Topology,
)


def _local_engine():
    """Return a local loop engine for read-only projections."""
    from modules.lazy_loop import LazyLoopEngine

    return LazyLoopEngine()


class BackendStatus(StrEnum):
    """Lifecycle state of a backend connection."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DEGRADED = "degraded"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class BackendDescriptor:
    """Read-only description shown in connection dialogs."""

    identifier: str
    display_name: str
    summary: str


class Backend(QObject):
    """Abstract interface every backend implementation must satisfy.

    Subclasses must:

    * implement :meth:`start`, :meth:`stop`, :meth:`send_command`,
      :meth:`refresh`, :meth:`resize_terminal`, :meth:`feed_terminal_input`;
    * emit ``status_changed`` whenever their connection lifecycle moves;
    * emit ``terminal_output`` whenever new bytes are available for the
      terminal widget;
    * emit ``sessions_changed`` / ``listeners_changed`` / ``operator_changed``
      when their snapshot of those collections changes;
    * emit ``event_logged`` to surface log lines in the GUI.

    Signals only carry plain Python dataclasses so the receiving widgets can
    be tested without booting the backend.
    """

    status_changed = Signal(BackendStatus)
    terminal_output = Signal(str)
    sessions_changed = Signal(list)
    listeners_changed = Signal(list)
    operator_changed = Signal(Operator)
    event_logged = Signal(EventRecord)
    topology_changed = Signal(Topology)
    dashboard_updated = Signal(DashboardPayload)
    beacon_result = Signal(BeaconResult)
    campaign_changed = Signal(list)
    campaign_overview_changed = Signal(object)
    loop_tasks_changed = Signal(list)
    loop_overview_changed = Signal(object)
    loop_skills_changed = Signal(list)
    loop_config_changed = Signal(object)
    loop_signals_changed = Signal(list)
    loop_intel_changed = Signal(object)
    timeline_changed = Signal(list)

    def __init__(self, descriptor: BackendDescriptor, parent: QObject | None = None) -> None:
        """Store the descriptor that uniquely identifies this backend."""
        super().__init__(parent)
        self._descriptor = descriptor
        self._status = BackendStatus.DISCONNECTED
        self._loop_intel = LoopIntel()

    @property
    def descriptor(self) -> BackendDescriptor:
        """Read-only identification for connection dialogs."""
        return self._descriptor

    @property
    def status(self) -> BackendStatus:
        """Current connection lifecycle state."""
        return self._status

    def _set_status(self, new_status: BackendStatus) -> None:
        """Set ``status`` and emit ``status_changed`` only on transition."""
        if new_status == self._status:
            return
        self._status = new_status
        self.status_changed.emit(new_status)

    def start(self) -> None:
        """Establish whatever underlying transport this backend uses."""
        raise NotImplementedError

    def stop(self) -> None:
        """Tear the underlying transport down cleanly."""
        raise NotImplementedError

    def send_command(self, command: str, target_session: str | None = None) -> None:
        """Submit ``command``, optionally scoped to ``target_session``."""
        raise NotImplementedError

    def refresh(self) -> None:
        """Force a re-fetch of sessions, listeners and operator info."""
        raise NotImplementedError

    def resize_terminal(self, columns: int, rows: int) -> None:
        """Inform the backend the terminal area was resized."""
        raise NotImplementedError

    def feed_terminal_input(self, data: str) -> None:
        """Feed raw keystrokes typed by the operator into the terminal."""
        raise NotImplementedError

    def known_sessions(self) -> Sequence[Session]:
        """Return the most recent snapshot of sessions, never ``None``."""
        return ()

    def known_listeners(self) -> Sequence[Listener]:
        """Return the most recent snapshot of listeners, never ``None``."""
        return ()

    def known_topology(self) -> Topology:
        """Return the most recent graph topology."""
        return Topology.empty()

    def known_campaigns(self) -> Sequence[CampaignSummary]:
        """Return the most recent snapshot of campaigns."""
        return ()

    def request_world_model(self) -> dict:
        """Request the current world model state as a dict. Returns empty dict on failure."""
        try:
            from modules.world_model import read_state_dict

            return read_state_dict(Path("sessions") / "world_model.json")
        except Exception:
            pass
        return {}

    def request_beacon_history(self, client_id: str) -> list[dict]:
        """Return the persistent command/result history for a beacon.

        Default implementation returns an empty list; backends that can reach
        the teamserver override this to fetch from the REST API.

        Args:
            client_id: The beacon id whose history is requested.

        Returns:
            An ordered list of record dicts (oldest first).
        """
        return []

    def request_campaigns(self) -> None:
        """Fetch the campaign explorer snapshot (optional, teamserver only)."""
        return None

    def request_loop_tasks(self) -> None:
        """Fetch the autonomous loop task board (optional, teamserver only)."""
        return None

    def request_loop_overview(self) -> None:
        """Fetch aggregate loop counters (optional, teamserver only)."""
        return None

    def control_loop_task(self, task_id: str, action: str) -> None:
        """Pause, resume or stop one loop task (optional, teamserver only).

        Args:
            task_id: Loop task identifier.
            action: ``pause``, ``resume`` or ``stop``.
        """
        return None

    def request_loop_skills(self) -> None:
        """Fetch loop skill packs and their toggle state (teamserver only)."""
        return None

    def set_loop_skill(self, skill_id: str, enabled: bool) -> None:
        """Toggle one loop skill pack (optional, teamserver only).

        Args:
            skill_id: Registered loop skill id.
            enabled: Whether the pack should be enabled.
        """
        return None

    def request_loop_config(self) -> None:
        """Emit the local configurator snapshot when no teamserver is attached."""
        try:
            from modules.loop import configurator

            snapshot = configurator.snapshot()
        except Exception:
            return
        self.loop_config_changed.emit(snapshot)

    def apply_loop_config(self, patch: dict) -> None:
        """Apply an allowlisted configurator patch locally or via HTTP.

        Args:
            patch: Mapping accepted by ``/api/loop/configurator``.
        """
        try:
            from modules.loop import configurator

            snapshot = configurator.apply(dict(patch or {}))
        except Exception as exc:
            self._log_config_error(exc)
            return
        self.loop_config_changed.emit(snapshot)

    def _log_config_error(self, exc: Exception) -> None:
        """Forward a local configurator failure to the event log."""
        try:
            from lazygui.services.models import EventLevel, EventRecord

            self.event_logged.emit(
                EventRecord.now(level=EventLevel.WARNING, source="loop-config", message=f"Loop config write failed: {exc}")
            )
        except Exception:
            pass

    def request_loop_intel(self, task_id: str = "") -> None:
        """Emit scenario experience, blind spots and epochs for one task."""
        try:
            from modules.lazy_engine import ExplorationGraph
            from modules.loop import task_brief
            from modules.loop.service import LoopService

            service = LoopService()
            wanted = str(task_id or "").strip()
            if not wanted:
                tasks = service.tasks()
                wanted = str(tasks[0].get("task_id", "")) if tasks else ""
            if not wanted:
                return
            engine = _local_engine()
            apt = service.task_apt_distil(wanted)
            brief = task_brief.build(wanted, ExplorationGraph(wanted), engine.assets, engine.store)
            intel = LoopIntel(
                task_id=wanted,
                apt_experience=str(brief.get("apt_experience", "")),
                apt_summary=dict(apt.get("summary", {}) or {}),
                observation_blindspots=str(brief.get("observation_blindspots", "")),
                planning_progress=str(brief.get("planning_progress", "")),
                epochs=tuple(dict(row) for row in (apt.get("epochs", []) or []) if isinstance(row, dict)),
            )
        except Exception:
            return
        if intel != self._loop_intel:
            self._loop_intel = intel
            self.loop_intel_changed.emit(intel)

    def request_loop_signals(self, task_id: str = "") -> None:
        """Emit deterministic passive traffic signals for the latest task."""
        try:
            from modules.loop.service import LoopService

            service = LoopService()
            wanted = str(task_id or "").strip()
            if not wanted:
                tasks = service.tasks()
                wanted = str(tasks[0].get("task_id", "")) if tasks else ""
            if not wanted:
                return
            rows = list(service.task_signals(wanted).get("signals") or [])
        except Exception:
            return
        self.loop_signals_changed.emit(rows)

    def request_timeline(self, limit: int = 100) -> None:
        """Fetch recent campaign-spine events (optional, teamserver only).

        Args:
            limit: Maximum number of events to request.
        """
        return None

    def web_base_url(self) -> str:
        """Return the teamserver HTTP base URL, or an empty string when local."""
        return ""

    def request_session_state(self) -> dict:
        """Request the current session state (creds, hashes, loot) as a dict."""
        result: dict[str, list] = {"credentials": [], "hashes": [], "loot": []}
        try:
            from pathlib import Path

            sessions_dir = Path("sessions")
            for fpath in sorted(sessions_dir.glob("credentials*.txt")):
                for line in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        parts = line.split(":", 2)
                        result["credentials"].append(
                            {
                                "username": parts[0] if parts else "",
                                "type": parts[1] if len(parts) > 1 else "password",
                                "source": fpath.name,
                            }
                        )
            for fpath in sorted(sessions_dir.glob("hash*")):
                for line in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line:
                        result["hashes"].append(line)
            loot_dir = sessions_dir / "loot"
            if loot_dir.exists():
                for fpath in sorted(loot_dir.iterdir()):
                    if fpath.is_file():
                        result["loot"].append({"name": fpath.name, "size": str(fpath.stat().st_size)})
        except Exception:
            pass
        return result
