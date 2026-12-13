"""Tests for lazygui animation helpers and toast notifications.

Covers fade/rise/pulse animation factories, window fade-in, toast stacking
limits and the severity-driven StatusBadge pill.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from lazygui.config.constants import AppConstants
from lazygui.services.backend import BackendStatus
from lazygui.services.models import EventLevel
from lazygui.theme.animations import fade_rise_in, fade_window_in
from lazygui.widgets.status_badge import StatusBadge
from lazygui.widgets.toast import ToastManager

_QAPP: QApplication | None = None


def _get_qapp() -> QApplication:
    global _QAPP
    if _QAPP is None:
        _QAPP = QApplication.instance() or QApplication([])
    return _QAPP


@pytest.fixture()
def constants() -> AppConstants:
    return AppConstants()


class TestAnimationFactories:
    """Animation factory contracts."""

    def test_fade_rise_in_returns_running_group(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        widget = QWidget()
        widget.resize(120, 40)
        widget.move(10, 20)
        widget.show()
        group = fade_rise_in(widget, constants)
        assert group.parent() is widget
        assert group.animationCount() == 2

    def test_fade_window_in_sets_opacity_target(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        window = QWidget()
        window.show()
        window.setWindowOpacity(0.0)
        fade_window_in(window, constants)
        assert window.windowOpacity() == 0.0


class TestToastManager:
    """Toast stacking and lifetime rules."""

    def test_show_toast_creates_popup(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.resize(800, 600)
        host.show()
        manager = ToastManager(host, constants)
        toast = manager.show_toast(level=EventLevel.WARNING, message="boom")
        assert toast.parent() is host
        assert manager.active_count == 1

    def test_visible_cap_enforced(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.resize(800, 600)
        host.show()
        manager = ToastManager(host, constants)
        for index in range(constants.animation.toast_visible_max + 2):
            manager.show_toast(level=EventLevel.ERROR, message=f"m{index}")
        assert manager.active_count == constants.animation.toast_visible_max

    def test_severity_selects_object_name(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.show()
        manager = ToastManager(host, constants)
        error_toast = manager.show_toast(level=EventLevel.ERROR, message="x")
        assert error_toast.objectName() == "ToastError"
        info_toast = manager.show_toast(level=EventLevel.INFO, message="y")
        assert info_toast.objectName() == "ToastInfo"


class TestStatusBadgePill:
    """StatusBadge severity property contract."""

    def test_severity_property_updates(self) -> None:
        _get_qapp()
        badge = StatusBadge()
        badge.set_status(BackendStatus.CONNECTED)
        assert badge.property("severity") == "connected"
        badge.set_status(BackendStatus.ERROR)
        assert badge.property("severity") == "error"

    def test_object_name_constant(self) -> None:
        _get_qapp()
        badge = StatusBadge()
        badge.set_status(BackendStatus.CONNECTED)
        assert badge.objectName() == "StatusBadge"
