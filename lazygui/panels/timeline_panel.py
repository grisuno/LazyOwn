"""Campaign timeline panel.

Renders the campaign spine events served by ``/api/campaign/events``:
timestamp, event kind, host and title, newest first. Read-only view of
what the autonomous loop, chains and operators have done.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lazygui.config.constants import AppConstants
from lazygui.panels.base import PanelBase
from lazygui.services.backend import Backend
from lazygui.services.models import TimelineEvent


class TimelinePanel(PanelBase):
    """Dock panel listing campaign events in chronological order."""

    def __init__(
        self,
        constants: AppConstants,
        backend: Backend,
        parent: QWidget | None = None,
    ) -> None:
        """Build the timeline table and subscribe to backend updates."""
        super().__init__(
            constants=constants,
            backend=backend,
            identifier=constants.panel.timeline_panel_id,
            title=constants.panel.timeline_label,
            parent=parent,
        )
        self._events: tuple[TimelineEvent, ...] = ()
        self._build_ui()
        backend.timeline_changed.connect(self._on_events)

    def _build_ui(self) -> None:
        """Lay out the header and the event table."""
        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        self._summary = QLabel("No campaign events yet", container)
        self._summary.setObjectName("SubtitleLabel")
        layout.addWidget(self._summary)

        self._table = QTableWidget(0, 4, container)
        self._table.setHorizontalHeaderLabels(["Time", "Kind", "Host", "Title"])
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self._table, 1)
        self.setWidget(container)

    def _on_events(self, events: list) -> None:
        """Render the events newest first."""
        self._events = tuple(events)
        ordered = list(reversed(self._events))
        self._table.setRowCount(len(ordered))
        for row, event in enumerate(ordered):
            stamp = (
                datetime.fromtimestamp(event.timestamp).strftime("%Y-%m-%d %H:%M:%S") if event.timestamp else ""
            )
            values = (stamp, event.kind, event.host, event.title)
            for column, value in enumerate(values):
                item = self._table.item(row, column) or QTableWidgetItem()
                item.setText(value)
                self._table.setItem(row, column, item)
        self._summary.setText(f"{len(self._events)} campaign events")
