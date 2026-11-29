"""Compact pill badge that reflects a :class:`BackendStatus` value."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QWidget

from lazygui.services.backend import BackendStatus

_SEVERITY_BY_STATUS: dict[BackendStatus, str] = {
    BackendStatus.DISCONNECTED: "disconnected",
    BackendStatus.CONNECTING: "connecting",
    BackendStatus.CONNECTED: "connected",
    BackendStatus.DEGRADED: "degraded",
    BackendStatus.ERROR: "error",
}


class StatusBadge(QLabel):
    """Status pill whose ``severity`` property drives QSS colouring."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """Create the badge in the disconnected state."""
        super().__init__(parent)
        self.setObjectName("StatusBadge")
        self.set_status(BackendStatus.DISCONNECTED)

    def set_status(self, status: BackendStatus) -> None:
        """Update label text and the ``severity`` property driving QSS colour."""
        self.setText(status.value.capitalize())
        self.setProperty("severity", _SEVERITY_BY_STATUS[status])
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
