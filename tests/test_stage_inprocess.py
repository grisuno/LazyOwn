"""Diskless stager process model: fork by default, explicit in-process opt-in."""

from __future__ import annotations

from modules import bof_delivery


def test_stager_forks_by_default_and_honors_inprocess_flag():
    script = bof_delivery._FILELESS_STAGER_SCRIPT
    assert 'os.environ.get("BSB_INPROCESS")!="1" and os.fork()' in script
    assert "memfd_create" in script
    assert 'os.execve("/proc/self/fd/%d"%b' in script


def test_stager_writes_no_durable_artifacts():
    script = bof_delivery._FILELESS_STAGER_SCRIPT
    assert "/tmp/" not in script
    assert "os.write(b,e)" in script
    assert "os.write(f,n)" in script
