"""Reaper contract: orphan running tasks are harvested with proof of death.

Every scenario states Given, When, Then. A ``running`` task expires
when its recorded owner process is provably gone, or - without an owner
pid - when its heartbeat is older than the window. Fresh beats, live
owners, queued, paused past-rows and unknown fields never count as
evidence. Failures in the store shrink the scan instead of closing
anything.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from modules.lazy_reaper import DEFAULT_STALE_SECONDS, reap


class _FakeStore:
    """Task-store stub with the reaper's needed surface."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        """Bind rows mutably."""
        self.rows = rows

    def list(self):
        """Return task rows."""
        return list(self.rows)

    def get(self, task_id: str) -> dict | None:
        """Return the row by id."""
        for row in self.rows:
            if row.get("task_id") == task_id:
                return row
        return None

    def set_status(self, task_id: str, status: str) -> bool:
        """Stamp the status in place."""
        row = self.get(task_id)
        if row is None:
            return False
        row["status"] = status
        return True

    def _persist(self) -> None:
        """Persist (noop for the stub)."""
        return None


def _row(task_id: str, status: str, beat: float) -> dict[str, Any]:
    """Build one task row shape."""
    return {
        "task_id": task_id,
        "status": status,
        "runtime": {"last_beat": beat, "workers": 1},
    }


def test_stale_running_task_expires():
    """Given a beat older than the window, When reaping, Then the row expires once."""
    store = _FakeStore([_row("t0001", "running", 0.0)])
    counts = reap(store, now=DEFAULT_STALE_SECONDS + 60.0)
    assert counts == {"examined": 1, "expired": 1, "kept": 0}
    assert store.rows[0]["status"] == "timeout"
    assert store.rows[0]["runtime"]["abort_cause"] == "timeout"


def test_fresh_heartbeat_and_other_statuses_kept():
    """Given fresh/paused/queued rows, When reaping, Then nothing expires."""
    reference = 10000.0
    store = _FakeStore(
        [
            _row("t0001", "running", reference - 60.0),
            _row("t0002", "running", reference - DEFAULT_STALE_SECONDS - 99999.0),
            _row("t0003", "queued", 0.0),
            _row("t0004", "paused", 0.0),
        ]
    )
    store.rows[1]["runtime"]["last_beat"] = reference - DEFAULT_STALE_SECONDS - 10.0
    counts = reap(store, now=reference)
    assert counts["expired"] == 1 and counts["kept"] == 1
    assert store.rows[0]["status"] == "running"
    assert store.rows[2]["status"] == "queued"
    assert store.rows[3]["status"] == "paused"


def test_missing_beat_is_insufficient_evidence():
    """Given a running row with no beat, When reaping, Then it is kept, never harvested."""
    store = _FakeStore([_row("t0001", "running", 0.0)])
    del store.rows[0]["runtime"]
    counts = reap(store, now=999999.0)
    assert counts == {"examined": 1, "expired": 0, "kept": 1}


def test_unusable_store_reports_zero():
    """Given a store that crashes, When reaping, Then the summary degrades to zero."""

    class Broken:
        """Store raising on list()."""

        def list(self):
            """Raise to simulate a corrupt store."""
            raise RuntimeError("corrupt store")

    counts = reap(Broken(), now=999999.0)
    assert counts == {"examined": 0, "expired": 0, "kept": 0}


def _dead_pid() -> int:
    """Return a process id that is provably gone."""
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def test_dead_owner_pid_expires_despite_fresh_beat():
    """Given a dead owner pid, When reaping, Then the row expires even with a fresh beat."""
    row = _row("t0001", "running", 999999.0)
    row["owner_pid"] = _dead_pid()
    store = _FakeStore([row])
    counts = reap(store, now=1.0)
    assert counts == {"examined": 1, "expired": 1, "kept": 0}
    assert store.rows[0]["status"] == "timeout"
    assert "owner process is gone" in store.rows[0]["runtime"]["abort_detail"]


def test_dead_owner_pid_expires_without_runtime():
    """Given a dead owner and no heartbeat at all, When reaping, Then the row expires."""
    store = _FakeStore([{"task_id": "t0001", "status": "running", "owner_pid": _dead_pid()}])
    counts = reap(store, now=1.0)
    assert counts == {"examined": 1, "expired": 1, "kept": 0}


def test_live_owner_pid_keeps_stale_row():
    """Given a live owner pid, When reaping, Then the stale-beat row is kept."""
    row = _row("t0001", "running", 0.0)
    row["owner_pid"] = os.getpid()
    store = _FakeStore([row])
    counts = reap(store, now=DEFAULT_STALE_SECONDS + 60.0)
    assert counts == {"examined": 1, "expired": 0, "kept": 1}
    assert store.rows[0]["status"] == "running"


def test_invalid_owner_pid_falls_back_to_heartbeat():
    """Given a junk owner pid, When reaping, Then the heartbeat logic still applies."""
    row = _row("t0001", "running", 0.0)
    row["owner_pid"] = "not-a-pid"
    store = _FakeStore([row])
    counts = reap(store, now=DEFAULT_STALE_SECONDS + 60.0)
    assert counts["expired"] == 1


def test_permission_error_counts_as_alive(monkeypatch):
    """Given a pid we cannot signal but which exists, When reaping, Then the row is kept."""

    def _deny(pid, sig):
        raise PermissionError

    monkeypatch.setattr("modules.lazy_reaper.os.kill", _deny)
    row = _row("t0001", "running", 0.0)
    row["owner_pid"] = 4242
    store = _FakeStore([row])
    counts = reap(store, now=DEFAULT_STALE_SECONDS + 60.0)
    assert counts == {"examined": 1, "expired": 0, "kept": 1}


def test_unexpected_oserror_counts_as_dead(monkeypatch):
    """Given a pid probe failing unexpectedly, When reaping, Then the row expires."""

    def _fail(pid, sig):
        raise OSError("boom")

    monkeypatch.setattr("modules.lazy_reaper.os.kill", _fail)
    row = _row("t0001", "running", 0.0)
    row["owner_pid"] = 4242
    store = _FakeStore([row])
    assert reap(store, now=1.0)["expired"] == 1


def test_negative_owner_pid_falls_back_to_heartbeat():
    """Given a negative owner pid, When reaping, Then a fresh beat keeps the row."""
    row = _row("t0001", "running", 999999.0)
    row["owner_pid"] = -5
    store = _FakeStore([row])
    assert reap(store, now=1.0) == {"examined": 1, "expired": 0, "kept": 1}
