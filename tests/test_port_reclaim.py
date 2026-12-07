"""Tests for C2 port reclaim and staging-port selection."""

from __future__ import annotations

import socket
import subprocess
import sys
import time

from modules import listener_manager, port_reclaim


def _free_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = int(probe.getsockname()[1])
    probe.close()
    return port


def _wait_listening(port: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def test_port_is_bindable_tracks_a_live_listener():
    port = _free_port()
    assert port_reclaim.port_is_bindable(port) is True
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", port))
    holder.listen(1)
    try:
        assert port_reclaim.port_is_bindable(port) is False
    finally:
        holder.close()


def test_reclaim_stops_stale_sessions_file_server(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--directory", str(sessions)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert _wait_listening(port) is True
        assert port_reclaim.reclaim_stale_file_server(port) is True
        assert port_reclaim.port_is_bindable(port) is True
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_reclaim_never_kills_an_unrelated_listener():
    port = _free_port()
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", port))
    holder.listen(1)
    try:
        assert port_reclaim.reclaim_stale_file_server(port) is False
        assert port_reclaim.port_is_bindable(port) is False
    finally:
        holder.close()


def test_find_staging_port_avoids_the_c2_port():
    c2_port = _free_port()
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("0.0.0.0", c2_port))
    holder.listen(1)
    try:
        chosen = listener_manager.find_staging_port(c2_port, avoid={c2_port})
        assert chosen != c2_port
        assert port_reclaim.port_is_bindable(chosen) is True
    finally:
        holder.close()
