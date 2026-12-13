"""Custom tool registry for the C2 dashboard.

A *tool* is one ``<name>.tool`` JSON document in the tools directory:
``{"toolname", "command", "trigger", "active"}``. The registry owns every
filesystem interaction (listing, validated lookup, atomic writes and
deletion) so the web layer stays a thin adapter and the same contract is
reusable from the CLI.

Names are normalised with :func:`werkzeug.utils.secure_filename`; a name
that changes under normalisation (path separators, traversal, dots) is
rejected instead of silently resolving to another file.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)

TOOL_SUFFIX = ".tool"


class ToolRegistryError(Exception):
    """Base error for tool registry operations."""


class ToolNotFound(ToolRegistryError):
    """Raised when a tool name does not resolve to a stored tool."""


class ToolValidationError(ToolRegistryError):
    """Raised when a tool name or payload fails validation."""


def render_command(command: str, config: dict[str, Any]) -> str:
    """Substitute ``{key}`` placeholders with the active payload values.

    Delegates to :func:`core.addon_args.render_command`, the single
    rendering contract shared by every command template consumer.

    Args:
        command: Raw command template from the operator form.
        config: The payload configuration mapping placeholder names.

    Returns:
        The command with every known placeholder replaced.
    """
    from core.addon_args import render_command as _render

    return _render(command, config or {})


class ToolRegistry:
    """Filesystem-backed registry of custom ``.tool`` definitions."""

    def __init__(self, tools_dir: str | Path) -> None:
        self._dir = Path(tools_dir)

    @property
    def directory(self) -> Path:
        """Return the tools directory this registry manages."""
        return self._dir

    def _path(self, name: str) -> Path:
        """Resolve one validated tool name to its ``.tool`` path."""
        safe = secure_filename(str(name))
        if not safe or safe != str(name):
            raise ToolValidationError(f"invalid tool name: {name!r}")
        return self._dir / f"{safe}{TOOL_SUFFIX}"

    def _read(self, path: Path) -> dict[str, Any]:
        """Read one tool document, raising ``ToolNotFound`` when broken."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("unreadable tool file %s: %s", path, type(exc).__name__)
            raise ToolNotFound(path.stem) from exc
        if not isinstance(data, dict):
            raise ToolNotFound(path.stem)
        data.setdefault("toolname", path.stem)
        return data

    def list(self) -> list[dict[str, Any]]:
        """Return every readable tool document with its ``filename``.

        Unreadable or non-object documents are skipped with a warning so
        one corrupt file never hides the whole list.
        """
        entries: list[dict[str, Any]] = []
        try:
            filenames = sorted(os.listdir(self._dir))
        except OSError:
            return entries
        for filename in filenames:
            if not filename.endswith(TOOL_SUFFIX):
                continue
            try:
                data = self._read(self._dir / filename)
            except ToolNotFound:
                continue
            data["filename"] = filename
            entries.append(data)
        return entries

    def names(self) -> list[str]:
        """Return the stored tool filenames (``.tool`` suffix included)."""
        try:
            return sorted(f for f in os.listdir(self._dir) if f.endswith(TOOL_SUFFIX))
        except OSError:
            return []

    def get(self, name: str) -> dict[str, Any]:
        """Return one tool document by name.

        Args:
            name: Tool name without the ``.tool`` suffix.

        Returns:
            The parsed tool document.

        Raises:
            ToolValidationError: The name is unsafe or empty.
            ToolNotFound: No readable tool exists under that name.
        """
        return self._read(self._path(name))

    def save(self, name: str, command: str, trigger: list[str], active: bool) -> dict[str, Any]:
        """Create or replace one tool document atomically.

        Args:
            name: Tool name without the ``.tool`` suffix.
            command: Fully rendered command line.
            trigger: Trigger keys that activate the tool.
            active: Whether the tool is enabled.

        Returns:
            The stored tool document.
        """
        path = self._path(name)
        data = {
            "toolname": path.stem,
            "command": command,
            "trigger": list(trigger),
            "active": bool(active),
        }
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(TOOL_SUFFIX + ".tmp")
        tmp.write_text(json.dumps(data, indent=4), encoding="utf-8")
        os.replace(tmp, path)
        return data

    def delete(self, name: str) -> None:
        """Delete one stored tool.

        Args:
            name: Tool name without the ``.tool`` suffix.

        Raises:
            ToolNotFound: The tool does not exist.
        """
        path = self._path(name)
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise ToolNotFound(path.stem) from exc


__all__ = [
    "TOOL_SUFFIX",
    "ToolNotFound",
    "ToolRegistry",
    "ToolRegistryError",
    "ToolValidationError",
    "render_command",
]
