"""Tests for the bounded cross-process file lock."""

from __future__ import annotations

import fcntl

import pytest

from core.atomic_store import file_lock


def _sidecar(path):
    return path.with_name(f".{path.name}.lock")


def _hold(path):
    handle = open(_sidecar(path), "w")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _release(handle):
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def test_timeout_raises_instead_of_hanging(tmp_path):
    target = tmp_path / "state.json"
    holder = _hold(target)
    try:
        with pytest.raises(TimeoutError):
            with file_lock(target, timeout=0.2):
                pass
    finally:
        _release(holder)


def test_lock_is_usable_after_holder_releases(tmp_path):
    target = tmp_path / "state.json"
    holder = _hold(target)
    with pytest.raises(TimeoutError):
        with file_lock(target, timeout=0.1):
            pass
    _release(holder)
    entered = False
    with file_lock(target, timeout=0.5):
        entered = True
    assert entered is True


def test_default_timeout_still_acquires_free_lock(tmp_path):
    target = tmp_path / "state.json"
    with file_lock(target):
        pass
