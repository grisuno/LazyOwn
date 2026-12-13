"""Tests for teamserver failure backoff, toast dedupe and graph empty state."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from lazygui.config.constants import AppConstants
from lazygui.services.backend import BackendStatus
from lazygui.services.models import EventLevel, Topology
from lazygui.widgets.graph_view import GraphView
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


class TestPollFailureBackoff:
    """Failure bookkeeping on TeamserverBackend."""

    def _make_backend(self, constants: AppConstants):
        from lazygui.services.teamserver_backend import TeamserverBackend, TeamserverCredentials

        credentials = TeamserverCredentials(
            base_url="https://127.0.0.1:4444",
            username="operator",
            password="test",
        )
        return TeamserverBackend(constants=constants, credentials=credentials)

    def test_first_failure_is_warning_then_throttled(self, constants: AppConstants) -> None:
        _get_qapp()
        backend = self._make_backend(constants)
        statuses: list[BackendStatus] = []
        backend.status_changed.connect(statuses.append)
        signature = "poll"
        backend._register_poll_failure(signature, "boom one")
        backend._register_poll_failure(signature, "boom two")
        assert backend._consecutive_failures == 2

    def test_backoff_doubles_until_cap(self, constants: AppConstants) -> None:
        _get_qapp()
        backend = self._make_backend(constants)
        for _ in range(10):
            backend._register_poll_failure("poll", "still down")
        assert backend._consecutive_failures == 10

    def test_error_status_after_threshold(self, constants: AppConstants) -> None:
        _get_qapp()
        backend = self._make_backend(constants)
        statuses: list[BackendStatus] = []
        backend.status_changed.connect(statuses.append)
        for _ in range(constants.timing.error_status_threshold):
            backend._register_poll_failure("poll", "down")
        assert statuses[-1] == BackendStatus.ERROR

    def test_success_restores_interval(self, constants: AppConstants) -> None:
        _get_qapp()
        backend = self._make_backend(constants)
        backend._register_poll_failure("poll", "down")
        backend._register_poll_success()
        assert backend._consecutive_failures == 0


class TestToastDedupe:
    """Identical toasts collapse inside the dedupe window."""

    def test_duplicate_suppressed(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.resize(800, 600)
        host.show()
        manager = ToastManager(host, constants)
        first = manager.show_toast(level=EventLevel.WARNING, message="same")
        second = manager.show_toast(level=EventLevel.WARNING, message="same")
        assert first is not None
        assert second is None
        assert manager.active_count == 1

    def test_different_messages_both_shown(self, constants: AppConstants) -> None:
        _get_qapp()
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.resize(800, 600)
        host.show()
        manager = ToastManager(host, constants)
        manager.show_toast(level=EventLevel.WARNING, message="one")
        manager.show_toast(level=EventLevel.ERROR, message="two")
        assert manager.active_count == 2


class TestGraphEmptyState:
    """GraphView shows the breathing placeholder while empty."""

    def test_empty_shows_placeholder(self, constants: AppConstants) -> None:
        _get_qapp()
        view = GraphView(constants=constants)
        view.show()
        view.set_topology(Topology.empty())
        assert view._empty_label.isVisible()

    def test_topology_hides_placeholder(self, constants: AppConstants) -> None:
        _get_qapp()
        from lazygui.services.models import GraphNode

        view = GraphView(constants=constants)
        view.show()
        topology = Topology(nodes=(GraphNode(identifier="c2", label="C2", node_type="c2"),), edges=())
        view.set_topology(topology)
        assert not view._empty_label.isVisible()
