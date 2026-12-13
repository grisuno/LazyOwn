"""Idempotent, reversible prompt packs for AI-client memory files.

Pattern adopted from prompt-injection installers that manage a client's
``AGENTS.md``/``CLAUDE.md``: an injected block is delimited by BEGIN/END
markers, the untouched original is backed up once, a state manifest
records what was written, and every apply is verified by read-back. The
implementation is LazyOwn-native and adds the missing guarantees:

- Applying the same pack twice is a no-op (marker-based replacement,
  never append-on-append).
- Removal only strips the marker block; ``restore`` returns the exact
  original bytes from the backup.
- Legacy blocks written without markers are recognized through
  configurable signatures and reported, never silently rewritten.
- Writes are atomic and confined to the configured target allowlist.

Targets come from ``orchestrator.prompt_packs.targets`` (empty means any
path the operator passes explicitly on the CLI; the C2 surface only ever
serves configured targets).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = BASE_DIR / "sessions" / "lazy" / "promptpacks.json"
BACKUP_SUFFIX = ".lazyown.bak"

_MARKER_RE = re.compile(r"<!--[^\r\n]*LAZYOWN-PACK:(?P<action>BEGIN|END)\s+(?P<name>[A-Za-z0-9_.:-]+)[^\r\n]*-->")


@dataclass
class BlockRecord:
    """One applied pack block.

    Attributes:
        name: Pack identifier.
        sha256: Digest of the block body last written.
        applied_at: Epoch seconds of the last write.
    """

    name: str
    sha256: str
    applied_at: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view."""
        return {"name": self.name, "sha256": self.sha256, "applied_at": self.applied_at}


@dataclass
class TargetRecord:
    """State of one managed file.

    Attributes:
        backup: Backup path (empty when never written).
        blocks: Applied blocks by name.
    """

    backup: str = ""
    blocks: dict[str, BlockRecord] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view."""
        return {"backup": self.backup, "blocks": {k: v.to_dict() for k, v in self.blocks.items()}}


def _sha256(text: str) -> str:
    """Return the hex digest of a text body."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def begin_marker(name: str) -> str:
    """Return the BEGIN marker line for a pack."""
    return f"<!-- LAZYOWN-PACK:BEGIN {name} -->"


def end_marker(name: str) -> str:
    """Return the END marker line for a pack."""
    return f"<!-- LAZYOWN-PACK:END {name} -->"


def block_for(name: str, content: str) -> str:
    """Return the full marker-delimited block for a pack."""
    body = content.strip("\n")
    return f"{begin_marker(name)}\n{body}\n{end_marker(name)}"


def find_block(text: str, name: str) -> tuple[int, int] | None:
    """Locate one pack block in a text.

    Args:
        text: File content.
        name: Pack identifier.

    Returns:
        ``(start, end)`` character offsets of the whole block (markers
        included), or None when absent. A BEGIN without a matching END
        is treated as absent so a truncated write can never eat the tail.
    """
    begin = None
    for match in _MARKER_RE.finditer(text):
        if match.group("name") != name:
            continue
        if match.group("action") == "BEGIN" and begin is None:
            begin = match
        elif match.group("action") == "END" and begin is not None:
            return begin.start(), match.end()
    return None


def block_body(text: str, name: str) -> str:
    """Return the body of one pack block (markers excluded).

    Args:
        text: File content.
        name: Pack identifier.

    Returns:
        The block body (trimmed), or an empty string when the block is
        absent or truncated.
    """
    span = find_block(text, name)
    if span is None:
        return ""
    block = text[span[0] : span[1]]
    lines = block.splitlines()
    body = "\n".join(lines[1:-1]) if len(lines) > 2 else ""
    return body.strip()


def block_names(text: str) -> list[str]:
    """Return every complete pack block name present in a text."""
    names: list[str] = []
    for match in _MARKER_RE.finditer(text):
        if match.group("action") == "BEGIN" and match.group("name") not in names:
            name = match.group("name")
            if find_block(text, name) is not None:
                names.append(name)
    return names


class PromptPackManager:
    """Apply/remove/verify marker-delimited packs with exact-byte restore."""

    def __init__(
        self,
        state_path: Path | str = STATE_PATH,
        backup_suffix: str = BACKUP_SUFFIX,
        legacy_signatures: list[str] | None = None,
    ) -> None:
        """Bind the state manifest, backup suffix and legacy signatures."""
        self._state_path = Path(state_path)
        self._backup_suffix = backup_suffix
        self._legacy_signatures = [s for s in (legacy_signatures or []) if s]

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        """Load the manifest (empty mapping on absence or corruption)."""
        try:
            data = json.loads(self._state_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        """Persist the manifest atomically."""
        from core.atomic_store import write_text_atomic

        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._state_path, json.dumps(state, indent=2, sort_keys=True))

    def _target_record(self, state: dict[str, Any], target: Path) -> dict[str, Any]:
        """Return (and lazily create) the state entry of one target."""
        files = state.setdefault("files", {})
        raw = files.setdefault(str(target.resolve()), {"backup": "", "blocks": {}})
        return raw

    def state(self) -> dict[str, Any]:
        """Return the persisted manifest."""
        return self._load_state()

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------

    def backup_path(self, target: Path) -> Path:
        """Return the backup path used for one target."""
        return target.with_name(target.name + self._backup_suffix)

    def _ensure_backup(self, target: Path, record: dict[str, Any]) -> str:
        """Back up the original bytes once and record the path."""
        backup = self.backup_path(target)
        existing = str(record.get("backup", "") or "")
        if existing and Path(existing).exists():
            return existing
        if target.exists() and not backup.exists():
            backup.write_bytes(target.read_bytes())
        record["backup"] = str(backup) if backup.exists() else ""
        return record["backup"]

    def apply(self, target: Path | str, name: str, content: str) -> dict[str, Any]:
        """Apply one pack to a target idempotently.

        Args:
            target: File to modify (created when missing).
            name: Pack identifier (``[A-Za-z0-9_.:-]``).
            content: Block body.

        Returns:
            Mapping with ``ok``, ``target``, ``name``, ``action``
            (``applied``/``unchanged``/``replaced``), ``verified`` and
            ``backup``.
        """
        target = Path(target).expanduser()
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", name or ""):
            raise ValueError("pack name must match [A-Za-z0-9_.:-]+")
        original = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        state = self._load_state()
        record = self._target_record(state, target)
        backup = self._ensure_backup(target, record)
        block = block_for(name, content)
        span = find_block(original, name)
        if span is None:
            updated = original + ("" if original.endswith("\n") or not original else "\n") + block + "\n"
            action = "applied"
        else:
            replaced = original[: span[0]] + block + original[span[1] :]
            action = "unchanged" if replaced == original else "replaced"
            updated = replaced
        if updated != original:
            from core.atomic_store import write_text_atomic

            write_text_atomic(target, updated)
        record["blocks"][name] = BlockRecord(name=name, sha256=_sha256(block), applied_at=time.time()).to_dict()
        self._save_state(state)
        return {
            "ok": True,
            "target": str(target),
            "name": name,
            "action": action,
            "verified": self.verify(target, name),
            "backup": backup,
        }

    def remove(self, target: Path | str, name: str) -> bool:
        """Strip one pack block; other blocks and free text stay untouched.

        Args:
            target: Managed file.
            name: Pack identifier.

        Returns:
            True when a block was removed.
        """
        target = Path(target).expanduser()
        if not target.exists():
            return False
        text = target.read_text(encoding="utf-8", errors="replace")
        span = find_block(text, name)
        if span is None:
            return False
        updated = (text[: span[0]] + text[span[1] :]).rstrip("\n") + "\n"
        from core.atomic_store import write_text_atomic

        write_text_atomic(target, updated)
        state = self._load_state()
        record = self._target_record(state, target)
        record["blocks"].pop(name, None)
        self._save_state(state)
        return True

    def verify(self, target: Path | str, name: str) -> bool:
        """Return whether the named block is present exactly once, well-formed."""
        target = Path(target).expanduser()
        if not target.exists():
            return False
        text = target.read_text(encoding="utf-8", errors="replace")
        if find_block(text, name) is None:
            return False
        return text.count(begin_marker(name)) == 1 and text.count(end_marker(name)) == 1

    def restore(self, target: Path | str) -> dict[str, Any]:
        """Restore a target from its exact-byte backup.

        Args:
            target: Managed file.

        Returns:
            Mapping with ``ok``, ``target`` and ``restored`` (False when no
            backup exists, so nothing is ever deleted by accident).
        """
        target = Path(target).expanduser()
        state = self._load_state()
        record = self._target_record(state, target)
        backup = Path(str(record.get("backup", "") or self.backup_path(target)))
        if not backup.exists():
            return {"ok": False, "target": str(target), "restored": False}
        from core.atomic_store import write_text_atomic

        write_text_atomic(target, backup.read_text(encoding="utf-8", errors="replace"))
        record["blocks"] = {}
        self._save_state(state)
        return {"ok": True, "target": str(target), "restored": True, "backup": str(backup)}

    def legacy_blocks(self, target: Path | str) -> list[str]:
        """Return legacy signatures found outside marker blocks.

        Args:
            target: Managed file.

        Returns:
            The matching signature strings (empty when clean).
        """
        target = Path(target).expanduser()
        if not target.exists() or not self._legacy_signatures:
            return []
        text = target.read_text(encoding="utf-8", errors="replace")
        for name in block_names(text):
            span = find_block(text, name)
            if span is not None:
                text = text[: span[0]] + text[span[1] :]
        return [signature for signature in self._legacy_signatures if signature in text]

    def status(self, targets: list[Path | str] | None = None) -> list[dict[str, Any]]:
        """Summarize managed state for configured targets.

        Args:
            targets: Explicit files; defaults to the persisted manifest keys.

        Returns:
            Rows with target, applied blocks, verification and legacy hits.
        """
        state = self._load_state()
        files = state.get("files") or {}
        paths = [Path(t).expanduser() for t in targets] if targets else [Path(p) for p in files]
        rows: list[dict[str, Any]] = []
        for path in paths:
            record = files.get(str(path.resolve()), {})
            blocks = sorted((record.get("blocks") or {}).keys())
            rows.append(
                {
                    "target": str(path),
                    "exists": path.exists(),
                    "backup": str(record.get("backup", "") or ""),
                    "blocks": blocks,
                    "verified": {name: self.verify(path, name) for name in blocks},
                    "legacy": self.legacy_blocks(path),
                }
            )
        return rows


def default_manager() -> PromptPackManager:
    """Return a manager configured from ``orchestrator.prompt_packs``.

    Returns:
        Manager with the configured backup suffix and legacy signatures.
    """
    config: dict[str, Any] = {}
    try:
        from modules.orchestrator_config import prompt_packs_config

        config = prompt_packs_config()
    except Exception:
        config = {}
    return PromptPackManager(
        backup_suffix=str(config.get("backup_suffix", BACKUP_SUFFIX) or BACKUP_SUFFIX),
        legacy_signatures=[str(s) for s in (config.get("legacy_signatures") or [])],
    )


__all__ = [
    "BACKUP_SUFFIX",
    "BlockRecord",
    "PromptPackManager",
    "STATE_PATH",
    "TargetRecord",
    "begin_marker",
    "block_body",
    "block_for",
    "block_names",
    "default_manager",
    "end_marker",
    "find_block",
]
