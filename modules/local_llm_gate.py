"""Cross-process concurrency gate for the local LLM server.

llama.cpp serves a fixed number of slots (``-np``); the default is one.
A thread lock only coordinates one process, so the loop and an offline
batch could oversubscribe the same server. This gate uses advisory file
locks on one file per slot, shared by every LazyOwn process on the host.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

ENV_LOCK_DIR = "LAZYOWN_LOCAL_LLM_LOCK_DIR"
DEFAULT_TIMEOUT_SEC = 300.0
_POLL_SEC = 0.05


def lock_dir() -> Path:
    """Return the shared lock directory.

    Returns:
        ``LAZYOWN_LOCAL_LLM_LOCK_DIR`` when exported, else
        ``sessions/lazy/local_llm`` under the repository.
    """
    raw = str(os.environ.get(ENV_LOCK_DIR, "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parent.parent / "sessions" / "lazy" / "local_llm"


class LocalLlmGate:
    """Slot semaphore shared across processes via advisory file locks."""

    def __init__(self, slots: int = 1, directory: Path | str | None = None) -> None:
        """Create the gate.

        Args:
            slots: Number of concurrent requests the server accepts. Must
                match the server's ``-np`` value.
            directory: Lock directory override.
        """
        self._slots = max(1, int(slots or 1))
        base = Path(directory) if directory is not None else lock_dir()
        base.mkdir(parents=True, exist_ok=True)
        self._paths = [base / f"slot_{index}.lock" for index in range(self._slots)]
        self._fallback = threading.Semaphore(self._slots)

    @property
    def slots(self) -> int:
        """Return the configured slot count."""
        return self._slots

    def _try_lock(self) -> int | None:
        if fcntl is None:
            return -1 if self._fallback.acquire(blocking=False) else None
        for path in self._paths:
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except OSError:
                os.close(fd)
        return None

    def _release(self, handle: int) -> None:
        if handle < 0:
            self._fallback.release()
            return
        if fcntl is None:
            return
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            os.close(handle)

    @contextlib.contextmanager
    def acquire(self, timeout: float = DEFAULT_TIMEOUT_SEC):
        """Hold one slot for the duration of the context.

        Args:
            timeout: Maximum seconds to wait for a free slot.

        Yields:
            The slot handle.

        Raises:
            TimeoutError: No slot became free before the deadline.
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        handle = self._try_lock()
        while handle is None:
            if time.monotonic() >= deadline:
                raise TimeoutError("local LLM slots busy")
            time.sleep(_POLL_SEC)
            handle = self._try_lock()
        try:
            yield handle
        finally:
            self._release(handle)


_GATE: LocalLlmGate | None = None
_SERVER_GATES: dict[tuple[str, int, str], LocalLlmGate] = {}
_GATE_LOCK = threading.Lock()


def server_lock_dir(base_url: str, root: Path | None = None) -> Path:
    """Return the per-server lock directory for one llama.cpp endpoint.

    Args:
        base_url: Normalized server base URL.
        root: Optional lock root override.

    Returns:
        Directory dedicated to that endpoint's slot lock files.
    """
    normalized = str(base_url or "").strip().rstrip("/") or "default"
    digest = hashlib.sha256(normalized.encode("utf-8", "replace")).hexdigest()[:16]
    return (Path(root) if root is not None else lock_dir()) / f"server_{digest}"


def gate_for(base_url: str, slots: int = 1, directory: Path | str | None = None) -> LocalLlmGate:
    """Return the cross-process gate for one llama.cpp server endpoint.

    Args:
        base_url: Server base URL; each endpoint gets its own lock directory.
        slots: Slot count matching that server's ``-np`` value.
        directory: Optional base lock directory override.

    Returns:
        Shared :class:`LocalLlmGate` keyed by endpoint and slot count.
    """
    normalized = str(base_url or "").strip().rstrip("/") or "default"
    count = max(1, int(slots or 1))
    root = Path(directory) if directory is not None else lock_dir()
    key = (normalized, count, str(root))
    with _GATE_LOCK:
        gate = _SERVER_GATES.get(key)
        if gate is None:
            gate = LocalLlmGate(slots=count, directory=server_lock_dir(normalized, root))
            _SERVER_GATES[key] = gate
        return gate


def shared_gate() -> LocalLlmGate:
    """Return the process-wide gate configured from the payload.

    Returns:
        The shared :class:`LocalLlmGate`.
    """
    global _GATE
    with _GATE_LOCK:
        if _GATE is None:
            from modules import orchestrator_config

            settings = orchestrator_config.local_llm_config()
            _GATE = LocalLlmGate(slots=int(settings.get("slots", 1) or 1))
        return _GATE


def reset_gate(gate: LocalLlmGate | None = None) -> None:
    """Replace the shared gate and clear per-server gates (tests).

    Args:
        gate: New gate, or None to rebuild lazily.
    """
    global _GATE
    with _GATE_LOCK:
        _GATE = gate
        _SERVER_GATES.clear()
