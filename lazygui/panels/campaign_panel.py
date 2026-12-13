"""Campaign explorer panel for the operator console.

Displays the campaign snapshot served by ``/api/campaign/overview``:
totals, the scoped frontier ranked by score, and the reasons behind each
candidate. Every fetch runs on the backend poller, never on the UI
thread, and the panel never sends shell commands on a timer.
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
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lazygui.config.constants import AppConstants
from lazygui.panels.base import PanelBase
from lazygui.services.backend import Backend


class CampaignPanel(PanelBase):
    """Dock panel displaying the campaign frontier."""

    def __init__(
        self,
        constants: AppConstants,
        backend: Backend,
        parent: QWidget | None = None,
    ) -> None:
        """Build the campaign frontier UI and subscribe to backend updates."""
        super().__init__(
            constants=constants,
            backend=backend,
            identifier="panel.campaign",
            title="Campaigns",
            parent=parent,
        )
        self._overview: dict = {}
        self._build_ui()
        backend.campaign_overview_changed.connect(self._on_overview)
        backend.request_campaigns()

    def _build_ui(self) -> None:
        """Lay out the summary, filter, frontier tree and actions."""
        container = QWidget(self)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        header = QHBoxLayout()
        self._summary = QLabel("Hosts 0 | Artifacts 0 | Shells 0 | Beacons 0", container)
        self._summary.setObjectName("SubtitleLabel")
        header.addWidget(self._summary)
        header.addStretch()
        refresh_btn = QPushButton("Refresh", container)
        refresh_btn.clicked.connect(self._backend.request_campaigns)
        header.addWidget(refresh_btn)
        explorer_btn = QPushButton("Explorer", container)
        explorer_btn.setToolTip("Open the web Campaign Explorer")
        explorer_btn.clicked.connect(self._open_explorer)
        header.addWidget(explorer_btn)
        layout.addLayout(header)

        self._filter_input = QLineEdit(container)
        self._filter_input.setPlaceholderText("Filter hosts, states or reasons...")
        self._filter_input.textChanged.connect(self._apply_filter)
        layout.addWidget(self._filter_input)

        self._tree = QTreeWidget(container)
        self._tree.setColumnCount(5)
        self._tree.setHeaderLabels(["Host", "State", "Scope", "Score", "Reasons"])
        self._tree.setRootIsDecorated(False)
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self._tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._tree.header().setStretchLastSection(True)
        layout.addWidget(self._tree)

        self.setWidget(container)

    def _on_overview(self, overview: object) -> None:
        """Render a campaign snapshot."""
        if not isinstance(overview, dict):
            return
        self._overview = overview
        totals = overview.get("totals") or {}
        if isinstance(totals, dict):
            self._summary.setText(
                f"Hosts {totals.get('hosts', 0)} | Artifacts {totals.get('artifacts', 0)} | "
                f"Stale {totals.get('stale', 0)} | Shells {totals.get('shells', 0)} | "
                f"Beacons {totals.get('beacons', 0)}"
            )
        rows = overview.get("frontier") or overview.get("hosts") or []
        self._tree.clear()
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            reasons = row.get("reasons") or []
            if isinstance(reasons, list):
                reason_text = ", ".join(str(reason) for reason in reasons[:4])
            else:
                reason_text = str(reasons)
            self._tree.addTopLevelItem(
                QTreeWidgetItem(
                    [
                        str(row.get("ip", "")),
                        str(row.get("state", "")),
                        "in" if row.get("in_scope") else "out",
                        str(row.get("score", "")),
                        reason_text,
                    ]
                )
            )
        self._apply_filter()

    def _apply_filter(self) -> None:
        """Hide rows that do not match the filter text."""
        needle = self._filter_input.text().lower().strip()
        for index in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(index)
            haystack = " ".join(item.text(column) for column in range(self._tree.columnCount())).lower()
            item.setHidden(bool(needle) and needle not in haystack)

    def _open_explorer(self) -> None:
        """Open the web Campaign Explorer for the connected teamserver."""
        base = self._backend.web_base_url()
        if base:
            QDesktopServices.openUrl(QUrl(f"{base}/campaign"))
