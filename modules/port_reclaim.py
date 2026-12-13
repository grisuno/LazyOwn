"""Reclaim the C2 port from a stale LazyOwn payload file server.

LazyOwn stages payloads by serving ``sessions/`` with
``python -m http.server``. That process is detached and outlives the
shell, so when its port equals ``c2_port`` the next C2 boot cannot bind
and the operator sees a crash on reopen. This module owns the single
implementation of "is this port free" and "stop only our own stale file
server holding it", so the C2 boot and the staging callers agree.

The reclaim is deliberately narrow: only a process whose command line is
the HTTP file server on this exact port and rooted at a ``sessions``
directory is signalled. An arbitrary listener is never killed.
"""

from __future__ import annotations

import glob
import os
import signal
import socket
import time

BIND_HOSTS = ("127.0.0.1",)
FILE_SERVER_MARKER = "http.server"
DIRECTORY_FLAG = "--directory"
SESSIONS_MARKER = "sessions"
WAIT_ATTEMPTS = 20
WAIT_INTERVAL_SEC = 0.1


def port_is_bindable(port: int) -> bool:
    """Return whether ``port`` can be bound on loopback.

    A probe bound to ``127.0.0.1`` already fails when any listener owns
    the port on a wildcard address, so the probe never binds to all
    interfaces.

    Args:
        port: TCP port to test.

    Returns:
        True when the bind probe succeeds, False otherwise.
    """
    for host in BIND_HOSTS:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, int(port)))
        except OSError:
            return False
        finally:
            probe.close()
    return True


def _cmdline_parts(cmdline_path: str) -> list[str]:
    """Return the argv tokens of one ``/proc/<pid>/cmdline`` entry."""
    try:
        with open(cmdline_path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\x00") if part]


def _matches_file_server(parts: list[str], port_token: str) -> bool:
    """Return whether argv tokens describe the staging file server."""
    if not parts or FILE_SERVER_MARKER not in parts:
        return False
    if port_token not in parts or DIRECTORY_FLAG not in parts:
        return False
    return any(SESSIONS_MARKER in part for part in parts)


def reclaim_stale_file_server(port: int) -> bool:
    """Stop a stale LazyOwn staging file server holding ``port``.

    Args:
        port: Port the file server is holding.

    Returns:
        True when at least one matching server was signalled and the port
        became bindable; False otherwise.
    """
    if port_is_bindable(port):
        return False
    port_token = str(int(port))
    signalled = False
    for cmdline_path in glob.glob("/proc/[0-9]*/cmdline"):
        parts = _cmdline_parts(cmdline_path)
        if not _matches_file_server(parts, port_token):
            continue
        try:
            pid = int(cmdline_path.split("/")[2])
        except (IndexError, ValueError):
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            signalled = True
        except OSError:
            continue
    if not signalled:
        return False
    for _ in range(WAIT_ATTEMPTS):
        if port_is_bindable(port):
            return True
        time.sleep(WAIT_INTERVAL_SEC)
    return False
