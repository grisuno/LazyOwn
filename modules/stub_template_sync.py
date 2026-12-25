"""Single home for the stage-download capacity contract of every stub template.

The Windows and Linux stage droppers cap their download buffer with a
``MAX_PAYLOAD_SIZE`` define. That contract lives in several homes (the tracked
templates under ``sessions/implant/`` and the owning repos cloned under
``external/.exploit/``); when the homes drift, the smaller cap silently
truncates the encrypted stage and the dropped executable is corrupt.

This module is the one place that knows the canonical value and can check or
restore it in every home. It never patches at import time: callers invoke
``synchronize()`` right before a build and ``verify_stage_cap()`` from tests
and the stage-cap contract gate.

Example:
    >>> from modules.stub_template_sync import verify_stage_cap
    >>> verify_stage_cap()  # doctest: +SKIP
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from core.atomic_store import write_text_atomic

REPO_ROOT = Path(__file__).resolve().parent.parent

STAGE_CAP_BYTES = 64 * 1024 * 1024
STAGE_CAP_FLOOR_BYTES = 16 * 1024 * 1024

_CAP_DEFINE_RE = re.compile(r"#define\s+MAX_PAYLOAD_SIZE\s+\((?P<a>\d+)\s*\*\s*(?P<b>\d+)\s*\*\s*(?P<c>\d+)\)[^\n]*")

CanonicalHome = tuple[str, str]

_WIN_CAP = "#define MAX_PAYLOAD_SIZE (1024 * 1024 * 64)  // 64 MB"
_LIN_CAP = "#define MAX_PAYLOAD_SIZE (64 * 1024 * 1024) // 64 MB"

TRACKED_TEMPLATE_HOMES: tuple[CanonicalHome, ...] = (
    ("sessions/implant/stub.c", _WIN_CAP),
    ("sessions/implant/stub_lin.c", _LIN_CAP),
)

EXTERNAL_HOME_RELPATHS: tuple[str, ...] = (
    "external/.exploit/beacon/stub.c",
    "external/.exploit/beacon/gen_beacon.sh",
)


class TemplateSyncError(RuntimeError):
    """Raised when a template home is missing or carries no cap define."""


def _candidate_paths() -> Iterator[tuple[Path, str]]:
    for relpath, canonical in TRACKED_TEMPLATE_HOMES:
        yield REPO_ROOT / relpath, canonical
    for relpath in EXTERNAL_HOME_RELPATHS:
        external_path = REPO_ROOT / relpath
        if external_path.is_file():
            yield external_path, _WIN_CAP


def _evaluate_cap(text: str) -> int:
    match = _CAP_DEFINE_RE.search(text)
    if not match:
        return 0
    a, b, c = int(match.group("a")), int(match.group("b")), int(match.group("c"))
    return a * b * c


def verify_stage_cap() -> list[tuple[str, int]]:
    """Report the stage cap of every template home.

    Args:
        None.

    Returns:
        List of ``(path, cap_bytes)``; ``cap_bytes`` is 0 when the home has
        no ``MAX_PAYLOAD_SIZE`` define.

    Raises:
        None.
    """
    report: list[tuple[str, int]] = []
    for path, _canonical in _candidate_paths():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            report.append((str(path), 0))
            continue
        report.append((str(path), _evaluate_cap(text)))
    return report


def synchronize() -> list[tuple[str, str]]:
    """Restore the canonical cap in every template home, fail-closed.

    Args:
        None.

    Returns:
        List of ``(path, action)`` where ``action`` is ``"ok"``, ``"restored"``
        or ``"missing"`` for each candidate home.

    Raises:
        TemplateSyncError: When a tracked template is missing or carries no
            ``MAX_PAYLOAD_SIZE`` define, or when a cap is below the floor and
            cannot be repaired.
    """
    results: list[tuple[str, str]] = []
    for path, canonical in _candidate_paths():
        if not path.is_file():
            if str(path) in {str(REPO_ROOT / rel) for rel, _ in TRACKED_TEMPLATE_HOMES}:
                raise TemplateSyncError(f"tracked template missing: {path}")
            results.append((str(path), "missing"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        cap = _evaluate_cap(text)
        if cap == STAGE_CAP_BYTES:
            results.append((str(path), "ok"))
            continue
        match = _CAP_DEFINE_RE.search(text)
        if not match:
            tracked = {str(REPO_ROOT / rel) for rel, _ in TRACKED_TEMPLATE_HOMES}
            if str(path) not in tracked:
                results.append((str(path), "missing"))
                continue
            raise TemplateSyncError(f"no MAX_PAYLOAD_SIZE define in {path}")
        write_text_atomic(path, _CAP_DEFINE_RE.sub(canonical, text, count=1))
        results.append((str(path), "restored"))
    return results
