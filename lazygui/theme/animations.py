"""Reusable Qt animation helpers for the operator console.

Every helper builds a standalone animation (or group) parented to the
animated widget, so callers never need to track animation lifetimes.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from lazygui.config.constants import AppConstants

_CURVE = QEasingCurve.Type.OutCubic
_KEEP_WHEN_STOPPED = QAbstractAnimation.DeletionPolicy.KeepWhenStopped


def fade_rise_in(widget: QWidget, constants: AppConstants) -> QParallelAnimationGroup:
    """Play a simultaneous fade-in and rise-into-place entrance on ``widget``.

    Args:
        widget: Widget to animate; it is expected to already be visible.
        constants: Shared constants carrying animation durations.

    Returns:
        The started animation group, parented to ``widget``.
    """
    animation = QParallelAnimationGroup(widget)
    animation.addAnimation(
        _opacity_animation(
            widget,
            start=0.0,
            end=1.0,
            duration=constants.animation.fade_in_ms,
        )
    )
    animation.addAnimation(
        _position_animation(
            widget,
            end=widget.pos(),
            duration=constants.animation.fade_in_ms,
            offset_px=constants.animation.rise_offset_px,
        )
    )
    animation.start(_KEEP_WHEN_STOPPED)
    return animation


def fade_out_then(widget: QWidget, constants: AppConstants, finished: Callable[[], None]) -> QPropertyAnimation:
    """Fade ``widget`` out and invoke ``finished`` once the fade completes.

    Args:
        widget: Visible widget to animate.
        constants: Shared constants carrying animation durations.
        finished: Zero-argument callable invoked after the fade.

    Returns:
        The started animation, parented to ``widget``.
    """
    animation = _opacity_animation(
        widget,
        start=1.0,
        end=0.0,
        duration=constants.animation.fade_out_ms,
    )
    animation.finished.connect(finished)
    animation.start(_KEEP_WHEN_STOPPED)
    return animation


def pulse(widget: QWidget, constants: AppConstants) -> QPropertyAnimation:
    """Play a quick attention pulse (dip and recover) on ``widget``.

    Args:
        widget: Visible widget to pulse.
        constants: Shared constants carrying animation durations.

    Returns:
        The started animation, parented to ``widget``.
    """
    animation = _opacity_animation(
        widget,
        start=1.0,
        end=1.0,
        duration=constants.animation.pulse_ms,
    )
    animation.setKeyValueAt(0.5, 0.45)
    animation.start(_KEEP_WHEN_STOPPED)
    return animation


def fade_window_in(window: QWidget, constants: AppConstants) -> QPropertyAnimation:
    """Fade a top-level window in using native ``windowOpacity``.

    Args:
        window: Top-level window expected to be visible with opacity 0.
        constants: Shared constants carrying animation durations.

    Returns:
        The started animation, parented to ``window``.
    """
    animation = QPropertyAnimation(window, b"windowOpacity", window)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setDuration(constants.animation.window_fade_ms)
    animation.setEasingCurve(_CURVE)
    animation.start(_KEEP_WHEN_STOPPED)
    return animation


def _opacity_animation(widget: QWidget, start: float, end: float, duration: int) -> QPropertyAnimation:
    """Build an opacity animation on ``widget`` via a graphics effect."""
    effect = widget.graphicsEffect()
    if not isinstance(effect, QGraphicsOpacityEffect):
        effect = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b"opacity", widget)
    animation.setStartValue(start)
    animation.setEndValue(end)
    animation.setDuration(duration)
    animation.setEasingCurve(_CURVE)
    return animation


def _position_animation(widget: QWidget, end: QPoint, duration: int, offset_px: int) -> QPropertyAnimation:
    """Build a rise-into-place animation ending at ``end``."""
    animation = QPropertyAnimation(widget, b"pos", widget)
    animation.setDuration(duration)
    animation.setEasingCurve(_CURVE)
    animation.setKeyValueAt(0.0, QPoint(end.x(), end.y() + offset_px))
    animation.setKeyValueAt(1.0, end)
    return animation
