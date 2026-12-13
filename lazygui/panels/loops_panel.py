"""Autonomous loop board panel.

Shows the C2 loop fleet (tasks, aggregate counters) and lets the operator
pause, resume or stop a task, launch a new ``auto_loop`` goal, open the web
Loop Console and request the handoff playbook of a finished task.
"""

from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lazygui.config.constants import AppConstants
from lazygui.panels.base import PanelBase
from lazygui.services.backend import Backend
from lazygui.services.models import LoopOverview, LoopTask


class LoopsPanel(PanelBase):
    """Dock panel for the autonomous loop fleet."""

    def __init__(
        self,
        constants: AppConstants,
        backend: Backend,
        parent: QWidget | None = None,
    ) -> None:
        """Build the loop board UI and subscribe to backend updates."""
        super().__init__(
            constants=constants,
            backend=backend,
            identifier=constants.panel.loops_panel_id,
            title=constants.panel.loops_label,
            parent=parent,
        )
        self._tasks: tuple[LoopTask, ...] = ()
        self._build_ui()
        backend.loop_tasks_changed.connect(self._on_tasks)
        backend.loop_overview_changed.connect(self._on_overview)
        self._refresh_buttons()

    def _build_ui(self) -> None:
        """Lay out the counters, launch row, task table and action buttons."""
        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        self._summary = QLabel("No loop tasks", container)
        self._summary.setObjectName("SubtitleLabel")
        layout.addWidget(self._summary)

        launch_row = QHBoxLayout()
        self._goal_edit = QLineEdit(container)
        self._goal_edit.setPlaceholderText("Goal for auto_loop")
        self._goal_edit.returnPressed.connect(self._launch_loop)
        launch_button = QPushButton("Launch", container)
        launch_button.setToolTip("Run auto_loop <goal> in the C2 shell")
        launch_button.clicked.connect(self._launch_loop)
        launch_row.addWidget(self._goal_edit, 1)
        launch_row.addWidget(launch_button)
        layout.addLayout(launch_row)

        self._table = QTableWidget(0, 5, container)
        self._table.setHorizontalHeaderLabels(["Task", "Goal", "Status", "Intents", "Findings"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.itemSelectionChanged.connect(self._refresh_buttons)
        layout.addWidget(self._table, 1)

        actions = QHBoxLayout()
        self._pause_button = QPushButton("Pause", container)
        self._pause_button.clicked.connect(lambda: self._control("pause"))
        self._resume_button = QPushButton("Resume", container)
        self._resume_button.clicked.connect(lambda: self._control("resume"))
        self._stop_button = QPushButton("Stop", container)
        self._stop_button.clicked.connect(lambda: self._control("stop"))
        self._handoff_button = QPushButton("Handoff", container)
        self._handoff_button.setToolTip("Run lazy_handoff <task> to print the successor playbook")
        self._handoff_button.clicked.connect(self._handoff)
        self._console_button = QPushButton("Loop Console", container)
        self._console_button.setToolTip("Open the web Loop Console in the browser")
        self._console_button.clicked.connect(self._open_console)
        for button in (
            self._pause_button,
            self._resume_button,
            self._stop_button,
            self._handoff_button,
            self._console_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.setWidget(container)

    def _selected_task_id(self) -> str:
        """Return the task id of the selected row, or an empty string."""
        row = self._table.currentRow()
        if row < 0 or row >= len(self._tasks):
            return ""
        return self._tasks[row].task_id

    def _on_tasks(self, tasks: list) -> None:
        """Render the loop task board."""
        self._tasks = tuple(tasks)
        self._table.setRowCount(len(self._tasks))
        for row, task in enumerate(self._tasks):
            values = (
                task.task_id[:8],
                task.goal,
                task.status,
                str(task.intents_pending),
                str(task.findings),
            )
            for column, value in enumerate(values):
                item = self._table.item(row, column) or QTableWidgetItem()
                item.setText(value)
                self._table.setItem(row, column, item)
        self._refresh_buttons()

    def _on_overview(self, overview: LoopOverview) -> None:
        """Render the aggregate loop counters."""
        self._summary.setText(
            f"Tasks {overview.tasks} | Running {overview.running} | Paused {overview.paused} | "
            f"Findings {overview.findings} | Pending approvals {overview.pending_approvals}"
        )

    def _refresh_buttons(self) -> None:
        """Enable selection-bound actions only when a row is selected."""
        has_selection = bool(self._selected_task_id())
        for button in (self._pause_button, self._resume_button, self._stop_button, self._handoff_button):
            button.setEnabled(has_selection)
        self._console_button.setEnabled(bool(self._backend.web_base_url()))

    def _control(self, action: str) -> None:
        """Send a control action for the selected task."""
        task_id = self._selected_task_id()
        if task_id:
            self._backend.control_loop_task(task_id, action)

    def _launch_loop(self) -> None:
        """Launch a new autonomous loop for the typed goal."""
        goal = self._goal_edit.text().strip()
        if not goal:
            return
        self._backend.send_command(f"auto_loop {goal}")
        self._goal_edit.clear()

    def _handoff(self) -> None:
        """Print the handoff playbook of the selected task in the console."""
        task_id = self._selected_task_id()
        if task_id:
            self._backend.send_command(f"lazy_handoff {task_id}")

    def _open_console(self) -> None:
        """Open the web Loop Console for the connected teamserver."""
        base = self._backend.web_base_url()
        if base:
            QDesktopServices.openUrl(QUrl(f"{base}/loop"))
