"""Path-confined YAML loading shared by the C2 monolith and its blueprints.

The C2 monolith (``lazyc2.py``) and the package modules under ``lazyc2/``
must resolve the same loader regardless of which one Python imports as
``lazyc2``. Keeping the implementation here, importable by both, removes
the ambiguity: the monolith re-exports these names and the package
imports them directly.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC

import yaml
from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)

SAFE_YAML_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]+\.(yml|yaml)$")
ALLOWED_BASE_DIRS = (
    "./templates",
    "./sessions",
    "./config",
)
MAX_YAML_BYTES = 10 * 1024 * 1024


def resolve_within(allowed_base: str, name: str) -> str | None:
    """Resolve ``name`` strictly within ``allowed_base``.

    Args:
        allowed_base: Directory the result must stay inside.
        name: Relative file name.

    Returns:
        The absolute real path when it lives under ``allowed_base``,
        otherwise ``None`` for any traversal attempt or symlink escape.
    """
    base_real = os.path.realpath(allowed_base)
    candidate = os.path.realpath(os.path.join(base_real, name))
    if not candidate.startswith(base_real + os.sep):
        return None
    return candidate


def load_yaml_safely(file_path: str) -> dict | None:
    """Load a YAML file safely with error handling and default values.

    The file name is sanitized and confined to :data:`ALLOWED_BASE_DIRS`
    (direct hit first, then one bounded walk), the size and readability
    are checked, and the parsed mapping gets the ``beacon_url`` and
    ``created_at`` defaults every campaign consumer expects.

    Args:
        file_path: Path or file name of the YAML document.

    Returns:
        The parsed mapping, or ``None`` when the file is invalid,
        missing, too large or outside the allowed directories.
    """
    try:
        if not file_path or not isinstance(file_path, str):
            logger.error("Invalid file_path: must be a non-empty string")
            return None

        raw_name = os.path.basename(file_path.strip())
        user_filename = secure_filename(raw_name)
        if not user_filename or not SAFE_YAML_NAME_RE.match(user_filename):
            logger.error("Invalid YAML filename")
            return None

        clean_path = None
        for base_dir in ALLOWED_BASE_DIRS:
            candidate = resolve_within(base_dir, user_filename)
            if candidate and os.path.isfile(candidate):
                clean_path = candidate
                break

        if clean_path is None:
            for base_dir in ALLOWED_BASE_DIRS:
                base_real = os.path.realpath(base_dir)
                for root, _dirs, files in os.walk(base_real):
                    if user_filename in files:
                        candidate = os.path.realpath(os.path.join(root, user_filename))
                        try:
                            if os.path.commonpath([base_real, candidate]) != base_real:
                                continue
                        except ValueError:
                            continue
                        if os.path.isfile(candidate):
                            clean_path = candidate
                            break
                if clean_path:
                    break

        if clean_path is None:
            logger.error("YAML file not found in allowed directories")
            return None

        file_size = os.path.getsize(clean_path)
        if file_size > MAX_YAML_BYTES:
            logger.error("YAML file too large")
            return None

        if not os.access(clean_path, os.R_OK):
            logger.error("No read permission for YAML file")
            return None

        from datetime import datetime

        with open(clean_path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)

            if data is None:
                logger.warning("Empty YAML file loaded")
                data = {}

            if not isinstance(data, dict):
                logger.error("YAML file must contain a dictionary")
                return None

            data.setdefault("beacon_url", "")
            data.setdefault("created_at", datetime.now(UTC).isoformat())
            return data

    except yaml.YAMLError:
        logger.exception("Invalid YAML content")
        return None
    except FileNotFoundError:
        logger.error("YAML file not found")
        return None
    except Exception:
        logger.exception("Error loading YAML")
        return None


__all__ = ["ALLOWED_BASE_DIRS", "MAX_YAML_BYTES", "SAFE_YAML_NAME_RE", "load_yaml_safely", "resolve_within"]
