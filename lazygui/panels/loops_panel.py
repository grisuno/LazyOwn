"""Autonomous loop board panel.

Shows the C2 loop fleet (tasks, aggregate counters) and lets the operator
pause, resume or stop a task, launch a new ``auto_loop`` goal, open the web
Loop Console and request the handoff playbook of a finished task.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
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
from lazygui.services.models import LoopIntel, LoopOverview, LoopSkill, LoopTask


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
        self._skills: tuple[LoopSkill, ...] = ()
        self._loop_config: dict = {}
        self._updating_skills = False
        self._build_ui()
        backend.loop_tasks_changed.connect(self._on_tasks)
        backend.loop_overview_changed.connect(self._on_overview)
        backend.loop_skills_changed.connect(self._on_skills)
        backend.loop_config_changed.connect(self._on_loop_config)
        backend.loop_signals_changed.connect(self._on_loop_signals)
        backend.loop_intel_changed.connect(self._on_loop_intel)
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
        self._model_summary = QLabel("Local Qwen: loading profile", container)
        self._model_summary.setObjectName("SubtitleLabel")
        layout.addWidget(self._model_summary)
        self._signals_summary = QLabel("Passive traffic signals: none", container)
        self._signals_summary.setObjectName("SubtitleLabel")
        layout.addWidget(self._signals_summary)
        self._intel_summary = QLabel("Apt experience / blind spots: none", container)
        self._intel_summary.setObjectName("SubtitleLabel")
        self._intel_summary.setWordWrap(True)
        layout.addWidget(self._intel_summary)

        launch_row = QHBoxLayout()
        self._goal_edit = QLineEdit(container)
        self._goal_edit.setPlaceholderText("Goal for auto_loop")
        self._goal_edit.returnPressed.connect(self._launch_loop)
        self._lab_edit = QLineEdit(container)
        self._lab_edit.setPlaceholderText("Lab/gym (optional)")
        self._lab_edit.setMaximumWidth(140)
        self._skills_edit = QLineEdit(container)
        self._skills_edit.setPlaceholderText("Skills csv (optional)")
        self._skills_edit.setMaximumWidth(160)
        launch_button = QPushButton("Launch", container)
        launch_button.setToolTip("Run auto_loop <goal> in the C2 shell")
        launch_button.clicked.connect(self._launch_loop)
        launch_row.addWidget(self._goal_edit, 1)
        launch_row.addWidget(self._lab_edit)
        launch_row.addWidget(self._skills_edit)
        launch_row.addWidget(launch_button)
        layout.addLayout(launch_row)

        epoch_row = QHBoxLayout()
        self._gym_edit = QLineEdit(container)
        self._gym_edit.setPlaceholderText("Gym id for epochs (e.g. first_blood_smb)")
        epoch_button = QPushButton("Gym epochs", container)
        epoch_button.setToolTip("Run gym epochs <id> in the console (use --dry-run there for previews)")
        epoch_button.clicked.connect(self._run_gym_epochs)
        epoch_row.addWidget(self._gym_edit, 1)
        epoch_row.addWidget(epoch_button)
        layout.addLayout(epoch_row)

        self._table = QTableWidget(0, 5, container)
        self._table.setHorizontalHeaderLabels(["Task", "Goal", "Status", "Intents", "Findings"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.itemSelectionChanged.connect(self._refresh_buttons)
        layout.addWidget(self._table, 1)

        skills_label = QLabel("Loop skill packs", container)
        skills_label.setObjectName("SubtitleLabel")
        layout.addWidget(skills_label)
        self._skills_table = QTableWidget(0, 3, container)
        self._skills_table.setHorizontalHeaderLabels(["Skill", "Order", "Enabled"])
        self._skills_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._skills_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._skills_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._skills_table.setMaximumHeight(150)
        self._skills_table.itemChanged.connect(self._on_skill_toggled)
        layout.addWidget(self._skills_table)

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
        self._configurator_button = QPushButton("Configurator", container)
        self._configurator_button.setToolTip("Open the loop configurator in the browser")
        self._configurator_button.clicked.connect(self._open_configurator)
        for button in (
            self._pause_button,
            self._resume_button,
            self._stop_button,
            self._handoff_button,
            self._console_button,
            self._configurator_button,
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

    def _on_loop_config(self, snapshot: object) -> None:
        """Render the resolved local-model profile embedded in loop config."""
        self._loop_config = dict(snapshot) if isinstance(snapshot, dict) else {}
        profile = self._loop_config.get("local_llm") or {}
        if not isinstance(profile, dict) or not profile:
            self._model_summary.setText("Local Qwen: profile unavailable")
            return
        self._model_summary.setText(
            f"Local Qwen: {profile.get('model', 'local-model')} | ctx {profile.get('context_tokens', '?')} | "
            f"prompt {profile.get('prompt_tokens', '?')} | slots {profile.get('slots', '?')} | "
            f"KV {profile.get('kv_cache_type', '?')} | thinking {str(profile.get('enable_thinking', False)).lower()}"
        )

    def _on_loop_signals(self, rows: list) -> None:
        """Render the compact passive traffic signal counter."""
        items = list(rows or [])
        high = sum(1 for row in items if str(row.get("severity", "")).lower() == "high")
        medium = sum(1 for row in items if str(row.get("severity", "")).lower() == "medium")
        self._signals_summary.setText(f"Passive traffic signals: {len(items)} ({high} high, {medium} medium)")

    def _on_loop_intel(self, intel: object) -> None:
        """Render scenario experience, blind spots and epochs of the latest task."""
        if not isinstance(intel, LoopIntel):
            return
        summary = dict(intel.apt_summary or {})
        epoch_count = len(intel.epochs)
        blindspots = "yes" if intel.observation_blindspots.strip() else "none"
        self._intel_summary.setText(
            f"Task {intel.task_id or '-'} | scenario={summary.get('scenario_key', '-')} "
            f"attempts={summary.get('attempts', 0)} success={summary.get('success_rate', 0.0)} | "
            f"blind spots={blindspots} | epochs={epoch_count}"
        )
        self._intel_summary.setToolTip(
            (intel.apt_experience or "")[:300] + ("\n" + intel.observation_blindspots if intel.observation_blindspots else "")
        )

    def _run_gym_epochs(self) -> None:
        """Run gym epochs for the typed gym id through the command channel."""
        gym_id = self._gym_edit.text().strip()
        if gym_id and all(ch.isalnum() or ch in "._-" for ch in gym_id):
            self._backend.send_command(f"gym epochs {gym_id}")
            self._gym_edit.clear()

    def _on_skills(self, skills: list) -> None:
        """Render the toggleable loop skill packs."""
        self._skills = tuple(skills)
        self._updating_skills = True
        try:
            self._skills_table.setRowCount(len(self._skills))
            for row, skill in enumerate(self._skills):
                name_item = QTableWidgetItem(skill.label or skill.skill_id)
                tip = skill.summary or skill.skill_id
                if skill.requires_lab and not skill.available:
                    tip += " (requires lab context)"
                name_item.setToolTip(tip)
                self._skills_table.setItem(row, 0, name_item)
                order_item = QTableWidgetItem(str(skill.order))
                order_item.setFlags(order_item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                self._skills_table.setItem(row, 1, order_item)
                enabled_item = QTableWidgetItem()
                enabled_item.setFlags(
                    (enabled_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    & ~Qt.ItemFlag.ItemIsEditable
                )
                enabled_item.setCheckState(
                    Qt.CheckState.Checked if skill.enabled else Qt.CheckState.Unchecked
                )
                enabled_item.setData(Qt.ItemDataRole.UserRole, skill.skill_id)
                if not skill.available:
                    enabled_item.setFlags(enabled_item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self._skills_table.setItem(row, 2, enabled_item)
        finally:
            self._updating_skills = False

    def _on_skill_toggled(self, item: QTableWidgetItem) -> None:
        """Send a skill toggle to the backend when the operator flips a check."""
        if self._updating_skills or item.column() != 2:
            return
        skill_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not skill_id:
            return
        self._backend.set_loop_skill(skill_id, item.checkState() == Qt.CheckState.Checked)

    def _refresh_buttons(self) -> None:
        """Enable selection-bound actions only when a row is selected."""
        has_selection = bool(self._selected_task_id())
        for button in (self._pause_button, self._resume_button, self._stop_button, self._handoff_button):
            button.setEnabled(has_selection)
        self._console_button.setEnabled(bool(self._backend.web_base_url()))
        self._configurator_button.setEnabled(bool(self._backend.web_base_url()))

    def _control(self, action: str) -> None:
        """Send a control action for the selected task."""
        task_id = self._selected_task_id()
        if task_id:
            self._backend.control_loop_task(task_id, action)

    def _launch_loop(self) -> None:
        """Launch a new autonomous loop for the typed goal and options."""
        goal = self._goal_edit.text().strip()
        if not goal:
            return
        parts = ["auto_loop"]
        lab = self._lab_edit.text().strip()
        if lab and all(ch.isalnum() or ch in "._-" for ch in lab):
            parts.extend(["--lab", lab])
        skills = self._skills_edit.text().strip()
        if skills and all(ch.isalnum() or ch in "._-," for ch in skills):
            parts.extend(["--skills", skills])
        parts.append(goal)
        self._backend.send_command(" ".join(parts))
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

    def _open_configurator(self) -> None:
        """Open the web loop configurator for the connected teamserver."""
        base = self._backend.web_base_url()
        if base:
            QDesktopServices.openUrl(QUrl(f"{base}/loop/configurator"))
