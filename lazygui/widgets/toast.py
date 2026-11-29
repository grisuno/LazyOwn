"""Animated toast notifications for operator events.

The :class:`ToastManager` parents up to ``toast_visible_max`` frameless
popups to a host widget, stacking them in the bottom-right corner. Each
toast fades in, holds for ``toast_duration_ms`` and fades out before being
destroyed. Colour is driven purely by QSS through the ``objectName``.
Identical messages inside ``toast_dedupe_window_ms`` are collapsed so
polling storms never flood the corner.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QWidget

from lazygui.config.constants import AppConstants
from lazygui.services.models import EventLevel
from lazygui.theme.animations import fade_out_then, fade_rise_in

_STYLED_BACKGROUND_ATTRIBUTE = Qt.WidgetAttribute.WA_StyledBackground

_SEVERITY_TO_OBJECT_NAME: dict[EventLevel, str] = {
    EventLevel.DEBUG: "ToastDebug",
    EventLevel.INFO: "ToastInfo",
    EventLevel.WARNING: "ToastWarning",
    EventLevel.ERROR: "ToastError",
    EventLevel.CRITICAL: "ToastError",
}


class ToastPopup(QLabel):
    """Single frameless toast label styled by severity via ``objectName``."""

    def __init__(self, message: str, level: EventLevel, constants: AppConstants, parent: QWidget | None = None) -> None:
        """Create the toast with the severity object name applied.

        Args:
            message: Text shown inside the toast.
            level: Severity selecting the accent colour from QSS.
            constants: Shared constants carrying geometry/durations.
            parent: Host widget the toast is parented to.
        """
        super().__init__(message, parent)
        self._constants = constants
        self.setObjectName(_SEVERITY_TO_OBJECT_NAME.get(level, "ToastInfo"))
        self.setAttribute(_STYLED_BACKGROUND_ATTRIBUTE, True)
        self.setWindowFlags(Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setWordWrap(True)
        self.setFixedSize(constants.animation.toast_width, constants.animation.toast_max_height)
        self.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.setMargin(constants.animation.toast_spacing_px * 2)


class ToastManager:
    """Owns the pool of active toasts for one host widget."""

    def __init__(self, host: QWidget, constants: AppConstants) -> None:
        """Bind the manager to ``host`` and shared constants.

        Args:
            host: Parent widget (usually the main window) anchoring toasts.
            constants: Shared constants carrying geometry/durations.
        """
        self._host = host
        self._constants = constants
        self._toasts: list[ToastPopup] = []
        self._dedupe_state: dict[str, float] = {}

    @property
    def active_count(self) -> int:
        """Number of toasts currently visible."""
        return len(self._toasts)

    def show_toast(self, level: EventLevel, message: str) -> ToastPopup | None:
        """Create, stack and animate a new toast for ``message``.

        Args:
            level: Severity selecting the accent colour from QSS.
            message: Text shown inside the toast.

        Returns:
            The newly created :class:`ToastPopup`, or None when the message
            was suppressed as a duplicate inside the dedupe window.
        """
        dedupe_key = f"{level.value}:{message}"
        now = time.monotonic()
        last_seen = self._dedupe_state.get(dedupe_key, 0.0)
        if (now - last_seen) * 1000.0 < self._constants.timing.toast_dedupe_window_ms:
            return None
        self._dedupe_state[dedupe_key] = now
        if len(self._toasts) >= self._constants.animation.toast_visible_max:
            oldest = self._toasts.pop(0)
            self._dismiss(oldest)
        toast = ToastPopup(message=message, level=level, constants=self._constants, parent=self._host)
        self._toasts.append(toast)
        toast.show()
        self._relayout()
        fade_rise_in(toast, self._constants)
        QTimer.singleShot(self._constants.timing.toast_duration_ms, lambda: self._auto_dismiss(toast))
        return toast

    def _auto_dismiss(self, toast: ToastPopup) -> None:
        """Remove the toast from the pool and fade it out."""
        if toast not in self._toasts:
            return
        self._toasts.remove(toast)
        self._dismiss(toast)
        self._relayout()

    def _dismiss(self, toast: ToastPopup) -> None:
        """Fade the toast out and schedule destruction after the fade."""
        fade_out_then(toast, self._constants, toast.deleteLater)

    def _relayout(self) -> None:
        """Stack visible toasts bottom-right, newest closest to the corner."""
        margin = self._constants.animation.toast_margin_px
        spacing = self._constants.animation.toast_spacing_px
        anchor_y = self._host.height() - margin
        for toast in reversed(self._toasts):
            anchor_y -= toast.height()
            toast.move(self._host.width() - toast.width() - margin, anchor_y)
            anchor_y -= spacing
