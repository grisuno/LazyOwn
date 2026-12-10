"""Corpus root resolution and configuration.

The corpus is operator-supplied telemetry that lives outside the
repository, under the configured heavy-asset storage root. This module is
the single place that decides where it lives and whether it is enabled;
every other corpus module asks it instead of reading the environment.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_SUBDIR = "reference-corpus"

ENV_CORPUS_ROOT = "LAZYOWN_REFERENCE_CORPUS"
ENV_GYM_ROOT = "GYM_INSTALL_PATH"

_FALLBACK_CORPUS_CONFIG: dict[str, Any] = {
    "enabled": True,
    "root": "",
    "calibration_weight": 0.25,
    "prior_weight": 0.3,
    "lessons_in_prompt": False,
    "batch_prompt_chars": 96000,
    "pseudonymize": True,
}


def reference_corpus_config() -> dict[str, Any]:
    """Return the resolved reference-corpus configuration.

    Only a missing orchestrator module falls back; a malformed profile or
    payload must surface as an error instead of silently reverting to
    defaults the operator never chose.
    """
    try:
        from modules.orchestrator_config import reference_corpus_config as _config
    except ImportError:
        return dict(_FALLBACK_CORPUS_CONFIG)
    return _config()


def gym_install_path() -> Path:
    """Resolve the configured heavy-asset storage root.

    Precedence matches the other gym consumers: explicit process export,
    then ``orchestrator.environment`` from the active profile and payload,
    then the sessions fallback. The configured value is never rewritten.

    Returns:
        Absolute storage root.
    """
    candidate = str(os.environ.get(ENV_GYM_ROOT, "") or "").strip()
    if not candidate:
        try:
            from modules import orchestrator_config
        except ImportError:
            orchestrator_config = None
        if orchestrator_config is not None:
            candidate = str(orchestrator_config.environment().get(ENV_GYM_ROOT, "") or "").strip()
    path = Path(candidate).expanduser() if candidate else Path("sessions/gym-storage")
    return path if path.is_absolute() else REPO_ROOT / path


def reference_root(create: bool = False) -> Path | None:
    """Resolve the local reference-corpus root.

    Precedence: ``LAZYOWN_REFERENCE_CORPUS``, then
    ``orchestrator.reference_corpus.root``, then the configured gym
    storage path plus ``reference-corpus``. Disabled returns ``None``.

    Args:
        create: Create the directory tree when True.

    Returns:
        Resolved path, or ``None`` when disabled.
    """
    config = reference_corpus_config()
    if not config.get("enabled", True):
        return None
    raw = str(os.environ.get(ENV_CORPUS_ROOT, "") or "").strip() or str(config.get("root", "") or "").strip()
    if raw:
        root = Path(raw).expanduser()
        if not root.is_absolute():
            root = REPO_ROOT / root
    else:
        root = gym_install_path() / CORPUS_SUBDIR
    if create:
        root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
    return root


def corpus_ready(root: Path | None = None) -> bool:
    """Return True when the resolved corpus root exists."""
    target = root if root is not None else reference_root()
    return bool(target and Path(target).is_dir())
