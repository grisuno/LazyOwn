"""Hard wall-clock deadline around a blocking call.

Socket timeouts do not bound DNS resolution (``getaddrinfo`` can hang for
minutes on hosts with dead VPN or IPv6 resolvers). Running the call in a
daemon worker thread frees the caller at the deadline; the worker dies with
the process.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


def bounded_call(call: Callable[[], Any], timeout_sec: float) -> Any:
    """Run ``call`` under a hard deadline.

    Args:
        call: Zero-argument callable.
        timeout_sec: Hard deadline in seconds.

    Returns:
        The callable result, or None on timeout or error. Never raises.
    """
    result: dict[str, Any] = {}

    def _runner() -> None:
        try:
            result["value"] = call()
        except Exception:
            result["value"] = None

    worker = threading.Thread(target=_runner, daemon=True, name="lazy-bounded-call")
    worker.start()
    worker.join(max(0.1, float(timeout_sec)))
    return result.get("value")


__all__ = ["bounded_call"]
