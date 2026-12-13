"""Single path resolution for the emulation subsystem.

Operations, TTP coverage state and staged emulation reports used to be
hardcoded at import time in three modules. They now resolve here, lazily,
so ``orchestrator.emulation.{operation_dir,ttp_state_path}`` (or the
``LAZYOWN_OPERATIONS_DIR`` / ``LAZYOWN_TTP_STATE_PATH`` environment
exports) can relocate them without touching code.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _configured(key: str, env: str, default: Path) -> Path:
    """Return an override from the environment, then orchestrator, then default.

    Args:
        key: Orchestrator ``emulation`` key name.
        env: Environment variable checked first.
        default: Built-in location.

    Returns:
        The resolved path (never created here).
    """
    env_value = str(os.environ.get(env, "") or "").strip()
    if env_value:
        return Path(env_value)
    try:
        from modules.orchestrator_config import emulation_config

        value = str(emulation_config().get(key, "") or "").strip()
        if value:
            return Path(value)
    except Exception:
        pass
    return default


def operations_dir(create: bool = False) -> Path:
    """Return the operations directory (optionally creating it).

    Args:
        create: Create the directory when missing.

    Returns:
        Directory holding ``<op_id>.json`` operation records.
    """
    path = _configured("operation_dir", "LAZYOWN_OPERATIONS_DIR", BASE_DIR / "sessions" / "operations")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def ttp_state_path() -> Path:
    """Return the persisted TTP coverage matrix path."""
    return _configured("ttp_state_path", "LAZYOWN_TTP_STATE_PATH", BASE_DIR / "sessions" / "ttp_coverage.json")


__all__ = ["BASE_DIR", "operations_dir", "ttp_state_path"]
