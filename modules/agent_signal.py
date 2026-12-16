"""Code-owned stop signal between a tool result and the agent runner.

A tool that must end the current agent turn (an operator question, an
interactive hand-off) returns :func:`stop_result`. The runner strips the
marker before the text reaches the model history, sets its stop flag and
returns instead of asking the model for another turn. The marker is a
control detail, never model-facing content.
"""

from __future__ import annotations

STOP_MARKER = "[[LAZYOWN_STOP]]"


def stop_result(message: str) -> str:
    """Wrap a tool message with the stop marker.

    Args:
        message: Text the model would see if the turn continued.

    Returns:
        The marked result string.
    """
    return f"{STOP_MARKER}{str(message or '')}"


def split_stop(content: object) -> tuple[str, bool]:
    """Split one tool result into ``(text, should_stop)``.

    Args:
        content: Raw tool result.

    Returns:
        The text without the marker and whether the runner must stop.
    """
    text = str(content or "")
    if text.startswith(STOP_MARKER):
        return text[len(STOP_MARKER) :], True
    return text, False
